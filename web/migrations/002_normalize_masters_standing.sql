-- Keep the internal value stable while ensuring graduate students do not
-- retain an undergraduate graduation year.
UPDATE students
SET class_year = NULL
WHERE academic_standing = 'Masters';

-- Normalize any legacy fellowship spelling and make Master’s-only
-- opportunities require the highest standing rank.
UPDATE fellowships
SET class_years = REPLACE(
        REPLACE(class_years, 'Master''s', 'Masters'),
        'Master’s',
        'Masters'
    );

UPDATE fellowships
SET minimum_standing_rank = CASE
    WHEN class_years LIKE '%Freshman%' OR class_years LIKE '%2029%' THEN 1
    WHEN class_years LIKE '%Sophomore%' OR class_years LIKE '%2028%' THEN 2
    WHEN class_years LIKE '%Junior%' OR class_years LIKE '%2027%' THEN 3
    WHEN class_years LIKE '%Senior%' OR class_years LIKE '%2026%' THEN 4
    WHEN class_years LIKE '%Masters%' THEN 5
    ELSE COALESCE(minimum_standing_rank, 1)
END;
