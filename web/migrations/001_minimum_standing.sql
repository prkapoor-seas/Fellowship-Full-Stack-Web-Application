ALTER TABLE students ADD COLUMN academic_standing TEXT
    CHECK (academic_standing IN ('Freshman','Sophomore','Junior','Senior','Masters'));

UPDATE students
SET academic_standing = CASE CAST(class_year AS TEXT)
    WHEN '2029' THEN 'Freshman'
    WHEN '2028' THEN 'Sophomore'
    WHEN '2027' THEN 'Junior'
    WHEN '2026' THEN 'Senior'
    ELSE academic_standing
END
WHERE academic_standing IS NULL;

ALTER TABLE fellowships ADD COLUMN minimum_standing_rank INTEGER NOT NULL DEFAULT 1
    CHECK (minimum_standing_rank BETWEEN 1 AND 5);

UPDATE fellowships
SET minimum_standing_rank = CASE
    WHEN class_years LIKE '%Freshman%' OR class_years LIKE '%2029%' THEN 1
    WHEN class_years LIKE '%Sophomore%' OR class_years LIKE '%2028%' THEN 2
    WHEN class_years LIKE '%Junior%' OR class_years LIKE '%2027%' THEN 3
    WHEN class_years LIKE '%Senior%' OR class_years LIKE '%2026%' THEN 4
    WHEN class_years LIKE '%Masters%' THEN 5
    ELSE 1
END;
