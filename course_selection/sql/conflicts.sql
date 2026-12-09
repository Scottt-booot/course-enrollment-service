SELECT existing.course_code, existing.title, existing.weekday,
       existing.start_minute, existing.end_minute
FROM offering AS target
JOIN selection AS enrolled
  ON enrolled.student_id = :student_id AND enrolled.status = 'Confirmed'
JOIN offering AS existing ON existing.course_code = enrolled.course_code
WHERE target.course_code = :course_code
  AND existing.course_code <> target.course_code
  AND existing.weekday = target.weekday
  AND existing.start_minute < target.end_minute
  AND target.start_minute < existing.end_minute
ORDER BY existing.start_minute, existing.course_code;
