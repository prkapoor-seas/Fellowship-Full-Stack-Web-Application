from sqlite3 import connect

import database
from Users import format_class_years, format_minimum_eligibility


def _create_eligibility_database(path):
    with connect(path) as conn:
        conn.executescript("""
            CREATE TABLE students (
                net_id TEXT PRIMARY KEY,
                class_year INTEGER,
                academic_standing TEXT,
                major TEXT
            );
            CREATE TABLE fellowships (
                fellowship_id INTEGER PRIMARY KEY,
                minimum_standing_rank INTEGER NOT NULL
            );
            INSERT INTO students VALUES
                ('freshman', 2029, 'Freshman', 'History'),
                ('senior', 2026, 'Senior', 'Computer Science'),
                ('masters', NULL, 'Masters', 'Data Science');
            INSERT INTO fellowships VALUES
                (1, 1),
                (2, 2),
                (3, 3),
                (4, 4),
                (5, 5);
        """)


def test_higher_standing_meets_lower_minimum(tmp_path, monkeypatch):
    database_path = tmp_path / "eligibility.sqlite"
    _create_eligibility_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.get_eligible_fellowship_ids("senior") == [1, 2, 3, 4]
    assert database.get_eligible_fellowship_ids("masters") == [1, 2, 3, 4, 5]
    assert database.get_eligible_fellowship_ids("freshman") == [1]


def test_display_expands_from_lowest_selected_standing():
    assert format_class_years("Junior,Senior") == "Junior,Senior,Master’s"
    assert format_class_years("2026,2027,2028") == "Sophomore,Junior,Senior,Master’s"


def test_minimum_eligibility_displays_only_lowest_standing():
    assert format_minimum_eligibility("Junior,Senior") == "Junior"
    assert format_minimum_eligibility("2026,2027,2028") == "Sophomore"
    assert format_minimum_eligibility("Masters") == "Master’s"


def test_masters_standing_has_correct_display_label(tmp_path, monkeypatch):
    database_path = tmp_path / "eligibility.sqlite"
    _create_eligibility_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    academic_info = database.get_student_academic_info("masters")
    assert academic_info["academic_standing"] == "Masters"
    assert academic_info["standing_display"] == "Master’s"
