WITH counts AS (
    SELECT o.course_code, o.capacity,
           COUNT(CASE WHEN s.status = 'Confirmed' THEN 1 END) AS confirmed,
           COUNT(CASE WHEN s.status = 'Pending' THEN 1 END) AS pending
    FROM offering AS o
    LEFT JOIN selection AS s
      ON s.course_code = o.course_code AND s.status IN ('Confirmed', 'Pending')
    WHERE :codes_json IS NULL
       OR o.course_code IN (SELECT value FROM json_each(:codes_json))
    GROUP BY o.course_code, o.capacity
)
SELECT course_code, capacity, confirmed, pending,
       capacity - confirmed AS remaining,
       confirmed >= capacity AS full
FROM counts
ORDER BY course_code;
