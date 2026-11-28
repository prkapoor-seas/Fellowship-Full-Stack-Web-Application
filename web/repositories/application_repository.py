from contextlib import closing
from sqlite3 import connect, IntegrityError
from web.exceptions import DuplicateApplicationError


def create_application(fellowship_id, student_net_id, questions, db_path="labsatyale.sqlite"):
    """
    Persist a new fellowship application in the database.
    """
    try:
        with closing(connect(db_path)) as conn:
            with closing(conn.cursor()) as cursor:
                cursor.execute("""
                   INSERT INTO applications (fellowship_id, student_net_id, questions)
                   VALUES (?, ?, ?)
                   """, (fellowship_id, student_net_id, questions))
                conn.commit()
    except IntegrityError as e:
        if e.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise DuplicateApplicationError("Student has already applied") from e
        else:
            raise