"""Interactive HTTP client for the course selection server."""

import argparse
import getpass
import json
import shlex
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

COMMON = """help                         Show available commands
login                        Prompt for username and password
register                     Create a student account
profile                      View your profile
phone NUMBER                 Update your phone
courses [CODE]               List courses or show one course
logout                       Clear this client session
quit                         Exit"""
STUDENT = """selections [STATUS]          View your selections
apply CODE                   Apply for an offering
drop CODE                    Drop your confirmed selection"""
ADMIN = """pending [CODE]               View pending applications
roster CODE                  View confirmed enrollments
approve ID / reject ID       Decide a pending application
stats [CODE ...]             View enrollment statistics
course-add                   Create an offering using prompts
course-edit CODE             Edit an offering using prompts
course-delete CODE           Delete an unused offering"""


class ClientError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Api:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.token = None
        self.role = None

    def call(self, method, path, data=None, **query):
        url = self.base + path
        if query:
            url += "?" + urlencode(query)
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        content = None
        if data is not None:
            content = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            with urlopen(Request(url, data=content, headers=headers, method=method), timeout=8) as response:
                return json.load(response)["data"]
        except HTTPError as error:
            # Decode a service rejection without replaying the operation.
            with error:
                try:
                    problem = json.load(error)["error"]
                    raise ClientError(problem["code"], problem["message"]) from None
                except (ValueError, KeyError, TypeError):
                    raise ClientError("HTTP_ERROR", f"Server returned HTTP {error.code}.") from None
        except (URLError, OSError):
            raise ClientError(
                "NETWORK_ERROR", "No response received. Check the server and reread state before retrying a change."
            ) from None
        except (ValueError, KeyError, TypeError):
            raise ClientError("INVALID_RESPONSE", "The server returned an invalid response.") from None


def _time_input(value):
    hours, minutes = (int(part) for part in value.split(":"))
    if hours < 0 or not 0 <= minutes < 60:
        raise ValueError("Use a time in HH:MM format.")
    return hours * 60 + minutes


def _time_display(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _meeting(row):
    return f"{DAYS[row['weekday'] - 1]} {_time_display(row['start_minute'])}–{_time_display(row['end_minute'])}"


def _table(rows, formatter):
    for row in rows:
        print(formatter(row))
    if not rows:
        print("No results.")


def _offering(row):
    return (f"{row['course_code']}  {row['title']}  {_meeting(row)}  {row['location']}  "
            f"{row['credits']} credits  {row['confirmed']}/{row['capacity']} confirmed")


def _stats(row):
    return (f"{row['course_code']}  {row['confirmed']}/{row['capacity']} confirmed  "
            f"{row['pending']} pending  {row['remaining']} remaining"
            + ("  FULL" if row["full"] else ""))


def _selection_result(row):
    print(f"{row['application_id']}  {row['course_code']}  {row['status']}")


def _password():
    return getpass.getpass("Password: ") if sys.stdin.isatty() else input("Password: ")


def _offer_prompt(edit=False):
    fields = (
        ("title", "Title", str), ("location", "Location", str),
        ("credits", "Credits", int), ("weekday", "Weekday (1=Mon, 7=Sun)", int),
        ("start_minute", "Start (HH:MM)", _time_input), ("end_minute", "End (HH:MM)", _time_input),
        ("capacity", "Capacity", int),
    )
    payload = {}
    if not edit:
        payload["course_code"] = input("Course code: ").strip()
    else:
        print("Press Enter to keep a field unchanged.")
    for key, label, transform in fields:
        value = input(f"{label}: ").strip()
        if value or not edit:
            payload[key] = transform(value)
    return payload


def _command(api, command, args):
    target = quote(args[0], safe="") if args else ""
    arity = {
        "help": 0, "login": 0, "register": 0, "logout": 0, "profile": 0, "phone": 1,
        "apply": 1, "drop": 1, "roster": 1, "approve": 1, "reject": 1,
        "course-add": 0, "course-edit": 1, "course-delete": 1,
    }
    if command in arity and len(args) != arity[command]:
        raise ValueError(f"Use help to see arguments for {command}.")
    if command in ("courses", "selections", "pending") and len(args) > 1:
        raise ValueError(f"{command} takes at most one argument.")

    if command == "help":
        print(COMMON)
        if api.role == "STUDENT":
            print(STUDENT)
        if api.role == "ADMIN":
            print(ADMIN)
    elif command in ("login", "register"):
        username = input("Username: ").strip()
        name = input("Name: ").strip() if command == "register" else ""
        data = {"username": username, "password": _password()}
        if command == "register":
            api.call("POST", "/accounts", data | {"name": name})
            print(f"Registered {username}. Use login to begin.")
        else:
            session = api.call("POST", "/sessions", data)
            api.token, api.role = session["token"], session["role"]
            print(f"Signed in as {session['username']} ({api.role}). Use help for commands.")
    elif command == "logout":
        api.token = api.role = None
        print("Signed out of this client.")
    elif command == "profile":
        profile = api.call("GET", "/me")
        print(f"{profile['display_name']} ({profile['username']})  {profile['phone'] or 'No phone'}")
    elif command == "phone":
        profile = api.call("PATCH", "/me", {"phone": args[0]})
        print(f"Phone saved: {profile['phone']}")
    elif command == "courses":
        if args:
            print(_offering(api.call("GET", "/offerings/" + target)))
        else:
            _table(api.call("GET", "/offerings"), _offering)
    elif command == "selections":
        query = {"status": args[0].capitalize()} if args else {}
        _table(api.call("GET", "/selections", **query),
               lambda row: f"{row['application_id']}  {row['course_code']}  {row['title']}  {row['status']}")
    elif command == "apply":
        _selection_result(api.call("POST", "/selections", {"course_code": args[0]}))
    elif command == "drop":
        rows = api.call("GET", "/selections", status="Confirmed")
        selected = next((row for row in rows if row["course_code"] == args[0].upper()), None)
        if selected is None:
            raise ClientError("NO_ACTIVE_ENROLLMENT", f"You have no confirmed enrollment for {args[0]}.")
        _selection_result(api.call("POST", f"/selections/{quote(selected['application_id'], safe='')}/drop"))
    elif command in ("pending", "roster"):
        filters = {"status": "Pending" if command == "pending" else "Confirmed"}
        if args:
            filters["course"] = args[0]
        _table(api.call("GET", "/admin/selections", **filters),
               lambda row: f"{row['application_id']}  {row['course_code']}  {row['title']}  {row['username']} "
               f"({row['display_name']})  {row['status']}")
    elif command in ("approve", "reject"):
        _selection_result(api.call("POST", f"/admin/selections/{target}/decision", {"decision": command}))
    elif command == "stats":
        filters = {"codes": ",".join(args)} if args else {}
        _table(api.call("GET", "/admin/enrollment-stats", **filters), _stats)
    elif command == "course-add":
        row = api.call("POST", "/offerings", _offer_prompt())
        print(f"Created {row['course_code']}.")
    elif command == "course-edit":
        row = api.call("PATCH", "/offerings/" + target, _offer_prompt(edit=True))
        print(f"Updated {row['course_code']}.")
    elif command == "course-delete":
        row = api.call("DELETE", "/offerings/" + target)
        print(f"Deleted {row['course_code']}.")
    else:
        raise ValueError("Unknown command. Use help.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    api = Api(args.port)
    print("Course Enrollment Service | Type help for commands.")
    while True:
        try:
            line = shlex.split(input("course> "))
            if not line:
                continue
            if line == ["quit"]:
                return
            _command(api, line[0].lower(), line[1:])
        except (EOFError, KeyboardInterrupt):
            print()
            return
        except ClientError as error:
            print(f"{error.code}: {error}")
        except ValueError as error:
            print(f"INVALID_INPUT: {error}")


if __name__ == "__main__":
    main()
