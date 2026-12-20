from sqlite3 import connect

import database
import fellowship


def _create_decision_database(path):
    with connect(path) as conn:
        conn.executescript("""
            CREATE TABLE labs (
                lab_num INTEGER PRIMARY KEY,
                faculty_net_id TEXT NOT NULL,
                lab_name TEXT NOT NULL
            );
            CREATE TABLE fellowships (
                fellowship_id INTEGER PRIMARY KEY,
                lab_num INTEGER NOT NULL,
                name TEXT NOT NULL
            );
            CREATE TABLE users (
                net_id TEXT PRIMARY KEY,
                first_name TEXT NOT NULL,
                email TEXT NOT NULL
            );
            CREATE TABLE applications (
                application_id INTEGER PRIMARY KEY,
                fellowship_id INTEGER NOT NULL,
                student_net_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'applied'
            );
            INSERT INTO labs VALUES
                (1, 'faculty1', 'Robotics Lab'),
                (2, 'faculty2', 'Vision Lab');
            INSERT INTO fellowships VALUES
                (10, 1, 'Robotics Fellowship'),
                (20, 2, 'Vision Fellowship');
            INSERT INTO users VALUES
                ('student1', 'Alex', 'alex@yale.edu'),
                ('student2', 'Sam', 'sam@yale.edu');
            INSERT INTO applications VALUES
                (100, 10, 'student1', 'applied'),
                (200, 20, 'student2', 'applied');
        """)


def test_faculty_can_accept_application_for_owned_fellowship(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.update_application_status(100, "faculty1", "accepted") is True

    with connect(database_path) as conn:
        status = conn.execute(
            "SELECT status FROM applications WHERE application_id = 100"
        ).fetchone()[0]
    assert status == "accepted"


def test_faculty_cannot_change_a_final_decision(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.update_application_status(100, "faculty1", "accepted") is True
    assert database.update_application_status(100, "faculty1", "rejected") is False

    with connect(database_path) as conn:
        status = conn.execute(
            "SELECT status FROM applications WHERE application_id = 100"
        ).fetchone()[0]
    assert status == "accepted"


def test_student_cannot_withdraw_a_final_application(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.update_application_status(100, "faculty1", "rejected") is True
    assert database.delete_application(10, "student1") is False

    with connect(database_path) as conn:
        application = conn.execute(
            "SELECT status FROM applications WHERE application_id = 100"
        ).fetchone()
    assert application == ("rejected",)


def test_student_can_withdraw_an_undecided_application(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.delete_application(10, "student1") is True

    with connect(database_path) as conn:
        application = conn.execute(
            "SELECT 1 FROM applications WHERE application_id = 100"
        ).fetchone()
    assert application is None


def test_faculty_cannot_decide_another_facultys_application(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.update_application_status(200, "faculty1", "rejected") is False

    with connect(database_path) as conn:
        status = conn.execute(
            "SELECT status FROM applications WHERE application_id = 200"
        ).fetchone()[0]
    assert status == "applied"


def test_invalid_application_status_is_rejected(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    assert database.update_application_status(100, "faculty1", "pending") is False


def test_acceptance_email_details_are_limited_to_owning_faculty(tmp_path, monkeypatch):
    database_path = tmp_path / "decisions.sqlite"
    _create_decision_database(database_path)
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    details = database.get_application_decision_details(100, "faculty1")
    assert details == {
        "status": "applied",
        "student_first_name": "Alex",
        "student_email": "alex@yale.edu",
        "fellowship_name": "Robotics Fellowship",
        "lab_name": "Robotics Lab",
    }
    assert database.get_application_decision_details(200, "faculty1") is None


def test_acceptance_email_uses_configured_smtp(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent["server"] = (host, port)
            sent["timeout"] = timeout

        def starttls(self):
            sent["tls"] = True

        def login(self, email, password):
            sent["login"] = (email, password)

        def sendmail(self, sender, recipient, message):
            sent["message"] = (sender, recipient, message)

        def quit(self):
            sent["quit"] = True

    monkeypatch.setenv("SMTP_EMAIL", "sender@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")
    monkeypatch.setattr(fellowship.smtplib, "SMTP", FakeSMTP)

    result = fellowship.send_acceptance_email({
        "student_first_name": "Alex",
        "student_email": "alex@yale.edu",
        "fellowship_name": "Robotics Fellowship",
        "lab_name": "Robotics Lab",
    })

    assert result is True
    assert sent["server"] == ("smtp.gmail.com", 587)
    assert sent["timeout"] == 10
    assert sent["message"][1] == "alex@yale.edu"
    assert "Robotics Fellowship" in sent["message"][2]
    assert sent["quit"] is True
