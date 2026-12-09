CREATE TABLE account (
    account_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE
        CHECK (username <> '' AND username NOT GLOB '*[^a-z0-9_]*'),
    password_hash TEXT NOT NULL CHECK (length(password_hash) > 0),
    display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
    phone TEXT,
    role TEXT NOT NULL CHECK (role IN ('STUDENT', 'ADMIN'))
) STRICT;

CREATE TABLE offering (
    course_code TEXT PRIMARY KEY
        CHECK (course_code <> '' AND course_code NOT GLOB '*[^A-Z0-9_]*'),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    location TEXT NOT NULL CHECK (length(trim(location)) > 0),
    credits INTEGER NOT NULL CHECK (credits > 0),
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 1 AND 7),
    start_minute INTEGER NOT NULL CHECK (start_minute >= 0),
    end_minute INTEGER NOT NULL
        CHECK (end_minute <= 1440 AND start_minute < end_minute),
    capacity INTEGER NOT NULL CHECK (capacity > 0)
) STRICT;

CREATE TABLE add_drop_window (
    window_id INTEGER PRIMARY KEY CHECK (window_id = 1),
    opens_on TEXT NOT NULL
        CHECK (opens_on >= '0001-01-01' AND date(opens_on, '+0 days') IS opens_on),
    closes_on TEXT NOT NULL CHECK (
        date(closes_on, '+0 days') IS closes_on AND closes_on >= opens_on
    )
) STRICT;

CREATE TABLE selection (
    application_id TEXT PRIMARY KEY CHECK (length(trim(application_id)) > 0),
    student_id INTEGER NOT NULL REFERENCES account(account_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    course_code TEXT NOT NULL REFERENCES offering(course_code)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    status TEXT NOT NULL DEFAULT 'Pending'
        CHECK (status IN ('Pending', 'Confirmed', 'Rejected', 'Dropped')),
    requested_at INTEGER NOT NULL,
    reviewed_by INTEGER REFERENCES account(account_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    reviewed_at INTEGER CHECK (reviewed_at >= requested_at),
    dropped_at INTEGER CHECK (dropped_at >= reviewed_at),
    CHECK (
        (status = 'Pending' AND reviewed_by IS NULL
            AND reviewed_at IS NULL AND dropped_at IS NULL)
        OR (status IN ('Confirmed', 'Rejected') AND reviewed_by IS NOT NULL
            AND reviewed_at IS NOT NULL AND dropped_at IS NULL)
        OR (status = 'Dropped' AND reviewed_by IS NOT NULL
            AND reviewed_at IS NOT NULL AND dropped_at IS NOT NULL)
    )
) STRICT;

CREATE UNIQUE INDEX selection_one_active_pair
    ON selection(student_id, course_code)
    WHERE status IN ('Pending', 'Confirmed');

-- Support course-level seat counts, reports, and offering references.
CREATE INDEX selection_course_status ON selection(course_code, status);
