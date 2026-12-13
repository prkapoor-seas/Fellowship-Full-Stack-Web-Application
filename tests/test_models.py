import pytest

from Users import (
    Application,
    AuthUser,
    Faculty,
    Fellowship,
    Labs,
    Users,
    format_class_years,
    format_minimum_eligibility,
    format_deadline,
    format_timestamp,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        ("", ""),
        ("2026-01-03", "Jan 3, 2026"),
        ("legacy", "legacy"),
    ],
)
def test_format_deadline(value, expected):
    assert format_deadline(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        ("2026-01-03T00:05:00", "Jan 3, 2026 · 12:05 AM"),
        ("2026-01-03 13:45:00", "Jan 3, 2026 · 1:45 PM"),
        ("legacy", "legacy"),
    ],
)
def test_format_timestamp(value, expected):
    assert format_timestamp(value) == expected


def test_format_class_years_handles_empty_unknown_and_minimum():
    assert format_class_years(None) == ""
    assert format_class_years("Postdoc") == "Postdoc"
    assert format_class_years("2027") == "Junior,Senior,Master’s"
    assert format_minimum_eligibility("2027") == "Junior"
    assert format_minimum_eligibility(None) == "Not specified"


def test_user_and_auth_user_serialization():
    user = Users("abc1", "Ada", "Lovelace", "ada@yale.edu", "student")
    auth_user = AuthUser("abc1", "Ada", "Lovelace", "ada@yale.edu", "student")
    assert user.to_tuple() == ("abc1", "Ada", "Lovelace", "ada@yale.edu", "student")
    assert user.to_dict()["email"] == "ada@yale.edu"
    assert auth_user.get_id() == "abc1"


def test_faculty_and_lab_accessors():
    faculty = Faculty("fac1", "Grace", "Hopper", "grace@yale.edu", "Computer Science")
    lab = Labs(2, "Systems Lab", "Grace Hopper", "lab@yale.edu", "CS", "Desc", "https://lab", "AKW")
    assert faculty.to_dict()["department"] == "Computer Science"
    assert lab.get_lab_name() == "Systems Lab"
    assert lab.get_website() == "https://lab"
    assert lab.to_tuple()[0] == 2


def test_fellowship_formats_legacy_years_and_deadline():
    fellowship = Fellowship(1, "Research", "Lab", "Faculty", "2027", "Desc", "2026-02-04", 5000, 3, "https://lab")
    assert fellowship.get_class_years() == "Junior,Senior,Master’s"
    assert fellowship.get_minimum_eligibility() == "Junior"
    assert fellowship.get_formatted_deadline() == "Feb 4, 2026"
    assert fellowship.to_dict()["application_count"] == 3


def test_application_formats_status_and_timestamp():
    application = Application(
        1, "stu1", 2, "Research", "Lab", "Faculty", "Junior", "Desc",
        "2026-02-04", 5000, "accepted", "2026-01-01T09:30:00", "Why",
    )
    assert application.get_status() == "accepted"
    assert application.get_formatted_applied_at() == "Jan 1, 2026 · 9:30 AM"
    assert application.get_questions() == "Why"
