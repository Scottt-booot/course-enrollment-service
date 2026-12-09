SELECT s.application_id, s.status, s.requested_at, s.reviewed_at, s.dropped_at,
       o.course_code, o.title, o.location, o.credits, o.weekday,
       o.start_minute, o.end_minute
FROM selection AS s
JOIN offering AS o ON o.course_code = s.course_code
WHERE s.student_id = :student_id
  AND (:status IS NULL OR s.status = :status)
ORDER BY s.requested_at, s.application_id;
