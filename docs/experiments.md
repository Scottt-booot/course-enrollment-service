# Reproducible experiments

The tests answer three questions. Can concurrent approvals violate an enrollment rule? Does an interrupted write leave a partial confirmation? Does the enrollment report use the added index and answer the same question?

## Reproduce

From the repository root with Python 3.12 and loopback sockets available:

```sh
experiment_dir="$(mktemp -d)"
ENROLLMENT_TRANSACTION_EVIDENCE="$experiment_dir/transactions.json" \
ENROLLMENT_QUERY_PLAN_EVIDENCE="$experiment_dir/plan.json" \
ENROLLMENT_REGRESSION_EVIDENCE="$experiment_dir/regression.json" \
python3.12 -B -m unittest discover -s tests -v
ls "$experiment_dir"
```

The tests create disposable databases. The JSON files report synthetic application identifiers, outcomes and row deltas, or query plans. They exclude login credentials and session tokens. [Regression harness](../tests/test_enrollment_regression.py)

## Approval and failure tests

Each race uses a separate HTTP session for each registrar request. A test connection holds the SQLite writer until both requests reach the write boundary on independent handler threads, then releases it. The scheduler determines the winner. The checks inspect HTTP results, stored selection status and the applicable enrollment invariant.

| Experiment | Expected and observed result |
| --- | --- |
| Two students compete for one seat | One approval commits. The other responds `COURSE_FULL` and remains Pending. Counts are one confirmed and one pending. |
| One student has two overlapping pending courses | One approval commits. The other responds `TIME_CONFLICT` and remains Pending. The confirmed timetable has no overlap. |
| Writer is held beyond the busy timeout | The request receives HTTP 503 with `Retry-After` and remains Pending. A fresh request succeeds after release when the seat is still available. |
| Failure after the approval UPDATE and before commit | The injected error causes rollback. The status and review fields match their pre-update values. A subsequent approval succeeds. |

The two races verify the protected outcomes for the implementation’s SQLite transaction protocol. The tests allow either request to win. [Test implementation](../tests/test_transactions.py)

## Enrollment report and index

The analysis fixture uses seed 42 to generate 1,200 synthetic students, 97 offerings, and 12,000 selection rows. Four of each student's ten offerings are drawn from eight popular offerings. The sample report selects a popular course (P001), a less popular course (P050) and an empty course (P097). Each comparison uses the same database, SQL and parameters, with `ANALYZE` after each index change. The partial unique index for active requests stays in place.

| SQLite 3.53.1 setting | Before adding the explicit index | With `selection(course_code, status)` |
| --- | --- | --- |
| Automatic indexes enabled | Automatic partial covering index on course code | Explicit covering index searched on course code and status |
| Automatic indexes disabled in both arms | Scan of selection for the left join | Explicit covering index searched on course code and status |

Both arms returned the same confirmed/pending counts: P001 **312/130**, P050 **42/22**, and P097 **0/0**. These observations describe the selected access path on the recorded SQLite version. This experiment measures plan shape and result equivalence. Latency and throughput would require a separate benchmark. [Experiment code](../tests/test_query_plan.py) · [Report SQL](../course_selection/sql/enrollment_stats.sql) · [SQLite query-plan documentation](https://www.sqlite.org/eqp.html)
