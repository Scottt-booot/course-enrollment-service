"""Run the local HTTP/JSON course selection server."""

import argparse
import json
import logging
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .service import CourseService, ServiceError, bad_input, course_code, forbidden, not_found, selection_status

LOG = logging.getLogger(__name__)
SESSION_SECONDS = 4 * 60 * 60
MAX_BODY = 16_384


class Sessions:
    def __init__(self):
        self._tokens = {}
        self._lock = threading.Lock()

    def issue(self, account):
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._tokens = {key: item for key, item in self._tokens.items() if item[1] > now}
            self._tokens[token] = (account, now + SESSION_SECONDS)
        return token

    def require(self, authorization):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            with self._lock:
                item = self._tokens.get(token)
                if item and item[1] > time.monotonic():
                    return item[0]
                self._tokens.pop(token, None)
        raise ServiceError(401, "AUTH_REQUIRED", "Log in to continue.")


def _role(account, required):
    if account["role"] != required:
        raise forbidden()


def _filters(query, *accepted):
    if set(query) - set(accepted) or any(len(values) != 1 for values in query.values()):
        raise bad_input("Supply at most one value for each supported filter.")
    return {key: values[0] for key, values in query.items()}


class Handler(BaseHTTPRequestHandler):
    def _body(self):
        size = self.headers.get("Content-Length", "")
        if not size.isascii() or not size.isdecimal() or len(size) > 8 or not 0 < int(size) <= MAX_BODY:
            raise bad_input("Send a nonempty JSON object of at most 16 KiB.")
        if self.headers.get_content_type() != "application/json":
            raise bad_input("The request body must be application/json.")
        try:
            body = json.loads(self.rfile.read(int(size)))
        except (ValueError, RecursionError):
            raise bad_input("The request body contains invalid JSON.") from None
        if not isinstance(body, dict):
            raise bad_input("The request body must be a JSON object.")
        return body

    def _dispatch(self):
        service = self.server.service
        try:
            target = urlsplit(self.path)
            path = tuple(unquote(part) for part in target.path.split("/")[1:])
            query = parse_qs(target.query, keep_blank_values=True, max_num_fields=16)
        except ValueError:
            raise bad_input("Invalid URL or too many filters.") from None
        method = self.command

        if method == "POST" and path == ("accounts",):
            return 201, service.register(self._body())
        if method == "POST" and path == ("sessions",):
            account = service.login(self._body())
            token = self.server.sessions.issue(account)
            return 200, {"token": token, "role": account["role"], "username": account["username"]}

        account = self.server.sessions.require(self.headers.get("Authorization", ""))
        account_id = account["account_id"]
        if path == ("me",):
            if method == "GET":
                return 200, service.profile(account_id)
            if method == "PATCH":
                return 200, service.update_profile(account_id, self._body())

        if path == ("offerings",):
            if method == "GET":
                return 200, service.offerings()
            if method == "POST":
                _role(account, "ADMIN")
                return 201, service.add_offering(self._body())
        if len(path) == 2 and path[0] == "offerings":
            code = course_code(path[1])
            if method == "GET":
                return 200, service.offerings(code)
            if method in ("PATCH", "DELETE"):
                _role(account, "ADMIN")
                if method == "PATCH":
                    return 200, service.edit_offering(code, self._body())
                return 200, service.delete_offering(code)

        if path == ("selections",):
            _role(account, "STUDENT")
            if method == "GET":
                status = selection_status(_filters(query, "status").get("status"))
                return 200, service.own_selections(account_id, status)
            if method == "POST":
                return 201, service.submit(account_id, course_code(self._body().get("course_code")))
        if len(path) == 3 and path[0] == "selections" and path[2] == "drop" and method == "POST":
            _role(account, "STUDENT")
            return 200, service.drop(account_id, path[1])

        if path == ("admin", "selections") and method == "GET":
            _role(account, "ADMIN")
            filters = _filters(query, "course", "status")
            code = course_code(filters["course"]) if "course" in filters else None
            return 200, service.review_list(code, selection_status(filters.get("status")))
        if len(path) == 4 and path[:2] == ("admin", "selections") and path[3] == "decision" and method == "POST":
            _role(account, "ADMIN")
            return 200, service.decide(account_id, path[2], self._body().get("decision"))
        if path == ("admin", "enrollment-stats") and method == "GET":
            _role(account, "ADMIN")
            raw_codes = _filters(query, "codes").get("codes")
            codes = [course_code(code) for code in raw_codes.split(",")] if raw_codes is not None else None
            return 200, service.statistics(codes)
        raise not_found("Endpoint")

    def _handle(self):
        try:
            status, result = self._dispatch()
            payload = {"data": result}
        except ServiceError as error:
            status, payload = error.status, {"error": {"code": error.code, "message": str(error)}}
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xff
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                status, name, message = 503, "DATABASE_BUSY", "Database is busy. Try the request again."
            else:
                LOG.exception("Database request failed")
                status, name, message = 500, "DATABASE_ERROR", "Database operation failed."
            payload = {"error": {"code": name, "message": message}}
        except TimeoutError:
            status = 408
            payload = {"error": {"code": "REQUEST_TIMEOUT", "message": "Request body timed out."}}
        except Exception:
            LOG.exception("Unexpected request failure")
            status = 500
            payload = {"error": {"code": "SERVER_ERROR", "message": "Request could not be completed."}}
        response = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(response)))
        if status == 503:
            self.send_header("Retry-After", "1")
        self.end_headers()
        self.wfile.write(response)

    do_GET = do_POST = do_PATCH = do_DELETE = _handle

    def setup(self):
        super().setup()
        self.connection.settimeout(10)


class CourseServer(ThreadingHTTPServer):
    def __init__(self, port, service):
        self.service = service
        self.sessions = Sessions()
        super().__init__(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="An initialized SQLite database")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    service = CourseService(args.database)
    try:
        with service._connection() as db:
            for table in ("account", "offering", "selection", "add_drop_window"):
                if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone() is None:
                    parser.error("Initialize the course database before starting the server.")
        with CourseServer(args.port, service) as server:
            print(f"Serving course selection on http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    except (OSError, sqlite3.Error, OverflowError) as error:
        parser.exit(1, f"Server startup failed: {error}\n")


if __name__ == "__main__":
    main()
