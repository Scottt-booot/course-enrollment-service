# Architecture and reuse

## Request path

```mermaid
flowchart LR
  Student[Student CLI] -->|HTTP JSON| Server[Loopback HTTP server]
  Registrar[Registrar CLI] -->|HTTP JSON| Server
  Server -->|Role and account checks| Service[Enrollment service]
  Service -->|Parameterized SQL| DB[(SQLite)]
```

The CLI holds a session token and presents results. The server checks roles at the route boundary and delegates to the service. The service checks ownership and business rules and controls SQLite transactions. A successful write is reported after commit. Loopback HTTP and in-memory sessions are defaults for running the reference implementation locally.

## Data model and rules

| Relation | Purpose |
| --- | --- |
| `account` | Canonical unique username, role, contact, and salted password verifier. |
| `offering` | Course code, capacity, and a single recurring weekday/time slot for the current catalog. |
| `add_drop_window` | Singleton policy for inclusive local student add/drop dates. |
| `selection` | One application ID per attempt, with student and offering references, state, and review/drop metadata. |

A request starts **Pending**. A registrar may confirm or reject a pending request. A confirmed request can be dropped during the student window. Terminal rows remain available as history, and a later application uses a fresh ID. A partial unique index protects the student–offering pair while its state is Pending or Confirmed. Foreign keys preserve references to students, reviewers, and offerings. Seat counts are derived from Confirmed rows. [Schema](../course_selection/sql/schema.sql) · [SQLite partial indexes](https://www.sqlite.org/partialindex.html)

## Transaction boundary

Approval uses one connection and starts `BEGIN IMMEDIATE` before reading the target row, the seat count, or the student's confirmed timetable. The service checks the Pending state and both business rules, updates the row, then commits. SQLite admits one writer at a time for this database. A concurrent approval either sees the committed result when it acquires the writer or receives a retryable busy response when the wait expires. A failed business check or injected write failure leaves the transaction rolled back. The same ordering applies to supported writes that change capacity, enrollment or meeting times. [Service](../course_selection/service.py) · [SQLite transaction semantics](https://www.sqlite.org/lang_transaction.html)

## Adapting the reference

| Target | Reuse | Adapt |
| --- | --- | --- |
| Workshop registration | Request history, capacity recheck, access checks, count queries, and last-seat test. | Replace recurring course slots with actual session dates and times. |
| Lab or equipment booking | Approval and rollback model, interval tests, and request API split. | Apply overlap checks to the booked resource. Choose whether the resource has capacity greater than one. |
| Multi-term registration | Role boundary, request lifecycle, reporting queries, and transaction tests. | Model terms and one-to-many meeting slots, scope date windows by term, and extend conflict checks across all meetings in the applicable term. |

For a different database engine, choose an explicit locking or isolation strategy and rerun the invariant tests under that engine. The SQLite writer lock establishes the ordering described above. [Experiment protocol](experiments.md)
