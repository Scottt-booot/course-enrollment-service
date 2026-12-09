# Background and related work

## Why enrollment merits a transaction

During open registration, students add and drop courses while administrators review requests and manage offerings. Seats and timetable compatibility can change between submission and review. The gap matters even in a small application. Two students can both submit a valid request for a single remaining seat. One student can also hold two pending requests for overlapping courses because neither request is on the confirmed timetable yet.

Approval is the point where a request starts using a seat and changes the timetable. This service rechecks both rules there. When approval succeeds, the original request becomes confirmed with the same application identifier. When capacity or a conflict blocks approval, the application stays pending and can be reviewed again. Rejected attempts and dropped enrollments remain in the student's history.

The same distinction informs reporting. A registrar needs confirmed enrollment to judge remaining capacity and pending demand to judge the review queue. Counting those states separately makes both figures traceable to the underlying rows. A course with zero applications still appears in the report.

## Research connections

### Online registration and student sectioning

Müller and Murray distinguish assigning students during timetabling, batch sectioning after a timetable exists, and online changes to student schedules. For this service, the relevant setting is the online adjustment of enrollment after offerings already have meeting times. Müller’s Purdue case study provides a concrete example of open registration following earlier request collection and scheduling. This repository focuses on student requests and registrar decisions for an existing catalog. Its tests cover operational constraints on those decisions. [Müller and Murray, 2010, Annals of Operations Research, 181, 249–269](https://doi.org/10.1007/s10479-010-0735-9) · [Müller, 2024, Student Scheduling at Purdue University](https://www.unitime.org/papers/patat24.pdf)

### Meeting times as intervals

Allen’s temporal relations distinguish adjacent intervals from overlapping ones. The implementation uses half-open intervals within a weekday. At 10:30, a course ending at 10:30 and a course starting at 10:30 can share a boundary. The SQL checks whether each interval starts before the other ends and whether both meetings occur on the same weekday. Tests verify overlap, adjacency, containment, and meetings on different days. [Allen, 1983, Maintaining Knowledge About Temporal Intervals, Figure 1](https://doi.org/10.1145/182.358434) · [Conflict query](../course_selection/sql/conflicts.sql) · [Database tests](../tests/test_database.py)

### Shared invariants and transaction isolation

Berenson and colleagues describe write skew as an isolation anomaly where transactions can update different records while violating a shared constraint. That mechanism helps explain why separate request rows do not, by themselves, protect a shared seat limit or timetable invariant. This implementation obtains SQLite’s write transaction before reading either rule, then applies the approval and commits. The concurrent tests check outcomes through HTTP and inspect persisted state. [Berenson et al., 1995, A Critique of ANSI SQL Isolation Levels, A5B](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/tr-95-51.pdf) · [SQLite transaction semantics](https://www.sqlite.org/lang_transaction.html) · [Transaction tests](../tests/test_transactions.py)
