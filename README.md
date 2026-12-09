# Course Enrollment Service

Course requests and seat availability change independently. A student can submit a valid request when a seat is open, and a registrar can review it after another student has taken that seat. This Python and SQLite reference implementation treats approval as a transaction that rechecks both capacity and the student's timetable before confirming enrollment.

The repository includes a two-role CLI, a local HTTP API, generated sample data, and reproducible tests for the last-seat race, overlapping approvals, rollback, and enrollment reporting. [Background and related work](docs/background-and-related-work.md)

## Quick start

Requirements are Python 3.12 or later, SQLite 3.38 or later with JSON support, Asia/Shanghai time-zone data, and a local filesystem that supports hard links. The application uses the Python standard library at runtime. Run the examples in the repository root.

In the first terminal, generate a fresh demo database and start the loopback server.

```sh
python3.12 -m course_selection.init_db demo demo.sqlite
python3.12 -m course_selection.server demo.sqlite
```

In each of two other terminals, open a client.

```sh
python3.12 -m course_selection.client
```

Use `login` with the corresponding synthetic fixture account. These credentials are for disposable local databases.

| Role | Username | Demo password |
| --- | --- | --- |
| Student | `demo_student` | `StudentDemo42` |
| Registrar | `demo_registrar` | `RegistrarDemo42` |

1. As the student, run `courses`, then `apply C202` to see a conflict with confirmed course C201.
2. Run `apply C203` and copy its returned application ID.
3. As the registrar, run `pending`, then `approve <APPLICATION_ID>` using the copied ID. Run `stats C201 C202 C203 C204`.
4. As the student, run `selections Confirmed` to verify the new enrollment.

Type `help` in either client for its available commands. Use a new database filename to repeat the demo. The initializer uses the current Asia/Shanghai date by default.

## Verify and adapt

```sh
python3.12 -B -m unittest discover -s tests -v
```

To install command-line entry points, activate a Python virtual environment and run `python -m pip install .`. The entry points are `enrollment-init`, `enrollment-server`, and `enrollment-client`. The package includes its SQL files.

- [Architecture and reuse](docs/architecture.md) explains the schema, request path, and transaction boundary, and maps the design to adjacent booking workflows.
- [Reproducible experiments](docs/experiments.md) describes how the concurrency, rollback, and index checks are run and interpreted.
- [Background and related work](docs/background-and-related-work.md) connects the engineering choices to registration practice, interval reasoning, and transaction isolation.
