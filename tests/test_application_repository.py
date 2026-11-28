import pytest
from sqlite3 import connect
from contextlib import closing

from web.repositories.application_repository import create_application
from web.exceptions import DuplicateApplicationError

from sqlite3 import IntegrityError

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

@pytest.fixture
def test_db(tmp_path):
    db_path = tmp_path / "test.sqlite"

    # Create database connection
    # Create applications table
    # Commit transaction
    # Close connection

    with closing(connect(db_path)) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute("""
                CREATE TABLE applications (
                application_id INTEGER PRIMARY KEY AUTOINCREMENT,
                fellowship_id INTEGER NOT NULL,
                student_net_id TEXT NOT NULL,
                questions TEXT,
                UNIQUE (fellowship_id, student_net_id)
            );""")
            conn.commit()
    return db_path

def test_successful_insertion(test_db):
    create_application(
        123,
        "abc12",
        "Test answer",
        db_path=test_db
    )
    with closing(connect(test_db)) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute("""
                SELECT fellowship_id, student_net_id, questions
                FROM applications;
                           """)
            row = cursor.fetchone()
            assert row == (123, "abc12", "Test answer")


def test_duplicate_insertion(test_db):
    # Insert an application
    create_application(
        123,
        "abc12",
        "Test answer",
        db_path=test_db
    )

    # Attempt to insert another application
    # with the same fellowship_id and student_net_id

    # Verify DuplicateApplicationError is raised
    with pytest.raises(DuplicateApplicationError):
        create_application(
            123,
            "abc12",
            "Different answer",
            db_path=test_db
        )

    # Query the database
    # Verify exactly one application exists
    with closing(connect(test_db)) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute("""
                           SELECT fellowship_id, student_net_id, questions
                           FROM applications;
                           """)
            rows = cursor.fetchall()
            assert len(rows) == 1

def test_not_null_constraint_violation(test_db):
    # Attempt insertion with student_net_id=None
    # Verify IntegrityError is raised
    # Verify the specific SQLite error name
    with pytest.raises(IntegrityError) as exc_info:
        create_application(
            123,
            None,
            "Test answer",
            db_path=test_db
        )

    assert exc_info.value.sqlite_errorname == "SQLITE_CONSTRAINT_NOTNULL"

    # Verify the database remains empty
    with closing(connect(test_db)) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute("""
                           SELECT fellowship_id, student_net_id, questions
                           FROM applications;
                           """)
            rows = cursor.fetchall()
            assert len(rows) == 0

def test_concurrent_duplicate_insertion(test_db):
    barrier = Barrier(2)

    def submit_application():
        barrier.wait(timeout=5)

        # Attempt to create an application
        # Return "success" if insertion succeeds
        try:
            create_application(
                123,
                "abc12",
                "Test answer",
                db_path=test_db
            )
            return "success"
        # Catch DuplicateApplicationError
        # and return "duplicate"
        except DuplicateApplicationError:
            return "duplicate"

    with ThreadPoolExecutor(max_workers=2) as executor:

        # Submit the function twice
        res1 = executor.submit(submit_application)
        res2 = executor.submit(submit_application)

        # Retrieve both results
        result1 = res1.result()
        result2 = res2.result()

    # Verify exactly one success and one duplicate
        assert (result1 == "success" and result2 == "duplicate") or (result1 == "duplicate" and result2 == "success")

    # Verify exactly one record exists in the database
    with closing(connect(test_db)) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute("""
                           SELECT fellowship_id, student_net_id, questions
                           FROM applications;
                           """)
            rows = cursor.fetchall()
            assert len(rows) == 1