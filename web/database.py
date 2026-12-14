from sqlite3 import Row, OperationalError
from db_connection import connect, is_postgres
from contextlib import closing
import json
import time

from werkzeug.security import check_password_hash, generate_password_hash

from Users import Faculty, Labs, Fellowship, AuthUser, Application, Applicant

_DATABASE_URL = 'labsatyale.sqlite'


def _ensure_message_table(conn):
    """Apply the messaging migration to databases created before this feature."""
    if is_postgres(conn):
        return
    conn.execute('''
        CREATE TABLE IF NOT EXISTS application_messages (
            message_id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            sender_net_id TEXT NOT NULL,
            recipient_net_id TEXT NOT NULL,
            body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 5000),
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            email_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (email_status IN ('pending', 'sending', 'sent', 'failed', 'skipped')),
            email_claimed_at INTEGER,
            FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE,
            FOREIGN KEY (sender_net_id) REFERENCES users(net_id),
            FOREIGN KEY (recipient_net_id) REFERENCES users(net_id)
        )
    ''')
    conn.execute('''CREATE INDEX IF NOT EXISTS idx_application_messages_thread
                    ON application_messages(application_id, message_id)''')
    if not any(row[1] == 'email_claimed_at'
               for row in conn.execute('PRAGMA table_info(application_messages)')):
        try:
            conn.execute('ALTER TABLE application_messages ADD COLUMN email_claimed_at INTEGER')
        except OperationalError as error:
            # Another web process may have added it after our PRAGMA check.
            if 'duplicate column name' not in str(error):
                raise


def _message_connection():
    conn = connect(_DATABASE_URL, timeout=10.0)
    conn.row_factory = Row
    if not is_postgres(conn):
        conn.execute('PRAGMA foreign_keys = ON')
    _ensure_message_table(conn)
    return conn


def _conversation(conn, application_id, user_net_id, lock=False):
    row = conn.execute('''
        SELECT a.application_id, a.status, a.student_net_id,
               l.faculty_net_id, f.name AS fellowship_name, l.lab_name,
               student.first_name || ' ' || student.last_name AS student_name,
               student.email AS student_email,
               faculty.first_name || ' ' || faculty.last_name AS faculty_name
        FROM applications a
        JOIN fellowships f ON f.fellowship_id = a.fellowship_id
        JOIN labs l ON l.lab_num = f.lab_num
        JOIN users student ON student.net_id = a.student_net_id
        JOIN users faculty ON faculty.net_id = l.faculty_net_id
        WHERE a.application_id = ?
          AND (a.student_net_id = ? OR l.faculty_net_id = ?)
    ''' + (' FOR UPDATE OF a' if lock and is_postgres(conn) else ''),
    (application_id, user_net_id, user_net_id)).fetchone()
    return dict(row) if row else None


def get_application_conversation(application_id, user_net_id):
    """Return a participant's conversation and its messages, or None."""
    with closing(_message_connection()) as conn:
        conversation = _conversation(conn, application_id, user_net_id)
        if conversation is None:
            return None
        rows = conn.execute('''
            SELECT message_id, sender_net_id, recipient_net_id, body,
                   created_at, email_status
            FROM application_messages
            WHERE application_id = ? ORDER BY message_id
        ''', (application_id,)).fetchall()
        conversation['messages'] = [dict(row) for row in rows]
        return conversation


def get_message_inbox(user_net_id):
    """List only applications in which the current user participates."""
    with closing(_message_connection()) as conn:
        rows = conn.execute('''
            SELECT a.application_id, a.status, f.name AS fellowship_name,
                   CASE WHEN a.student_net_id = ?
                     THEN faculty.first_name || ' ' || faculty.last_name
                     ELSE student.first_name || ' ' || student.last_name
                   END AS other_name,
                   (SELECT MAX(message_id) FROM application_messages m
                    WHERE m.application_id = a.application_id) AS last_message_id,
                   (SELECT m.body FROM application_messages m
                     WHERE m.application_id = a.application_id
                     ORDER BY m.message_id DESC LIMIT 1) AS last_message_body
            FROM applications a
            JOIN fellowships f ON f.fellowship_id = a.fellowship_id
            JOIN labs l ON l.lab_num = f.lab_num
            JOIN users student ON student.net_id = a.student_net_id
            JOIN users faculty ON faculty.net_id = l.faculty_net_id
            WHERE a.student_net_id = ? OR l.faculty_net_id = ?
            ORDER BY last_message_id DESC, a.application_id DESC
        ''', (user_net_id, user_net_id, user_net_id)).fetchall()
        return [dict(row) for row in rows]


def create_application_message(application_id, sender_net_id, body):
    """Insert only while the application is open; lock serializes with a decision."""
    body = body.strip()
    if not body or len(body) > 5000:
        raise ValueError('Message must contain 1 to 5000 characters.')
    with closing(_message_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = _conversation(conn, application_id, sender_net_id, lock=True)
        if conversation is None:
            return None
        if conversation['status'] == 'rejected':
            return False
        recipient_net_id = (conversation['faculty_net_id']
                            if sender_net_id == conversation['student_net_id']
                            else conversation['student_net_id'])
        email_status = ('skipped' if recipient_net_id == conversation['faculty_net_id']
                        else 'pending')
        cursor = conn.execute('''
            INSERT INTO application_messages
                (application_id, sender_net_id, recipient_net_id, body, email_status)
            VALUES (?, ?, ?, ?, ?) RETURNING message_id
        ''', (application_id, sender_net_id, recipient_net_id, body, email_status))
        message_id = cursor.fetchone()['message_id']
        conn.commit()
        return message_id


def claim_message_email(message_id, sender_net_id):
    """Claim one unsent email and return its server-derived recipient details."""
    with closing(_message_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''
            SELECT m.message_id, m.body, m.email_status,
                   recipient.email AS recipient_email,
                   sender.first_name AS sender_name, f.name AS fellowship_name
            FROM application_messages m
            JOIN applications a ON a.application_id = m.application_id
            JOIN fellowships f ON f.fellowship_id = a.fellowship_id
            JOIN users recipient ON recipient.net_id = m.recipient_net_id
            JOIN users sender ON sender.net_id = m.sender_net_id
            WHERE m.message_id = ? AND m.sender_net_id = ?
              AND recipient.role = 'student'
        ''' + (' FOR UPDATE OF m' if is_postgres(conn) else ''),
        (message_id, sender_net_id)).fetchone()
        if row is None or row['email_status'] not in ('pending', 'failed'):
            return None
        conn.execute('''UPDATE application_messages
                        SET email_status = 'sending', email_claimed_at = ?
                        WHERE message_id = ?''', (int(time.time()), message_id))
        conn.commit()
        return dict(row)


def claim_next_message_email():
    """Atomically claim a queued student email, including an expired worker lease."""
    now = int(time.time())
    with closing(_message_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''
            SELECT m.message_id, m.body, recipient.email AS recipient_email,
                   sender.first_name AS sender_name, f.name AS fellowship_name
            FROM application_messages m
            JOIN applications a ON a.application_id = m.application_id
            JOIN fellowships f ON f.fellowship_id = a.fellowship_id
            JOIN users recipient ON recipient.net_id = m.recipient_net_id
            JOIN users sender ON sender.net_id = m.sender_net_id
            WHERE recipient.role = 'student'
              AND (m.email_status = 'pending'
                   OR (m.email_status = 'sending' AND
                       (m.email_claimed_at IS NULL OR m.email_claimed_at < ?)))
            ORDER BY m.message_id LIMIT 1
        ''' + (' FOR UPDATE OF m SKIP LOCKED' if is_postgres(conn) else ''),
        (now - 120,)).fetchone()
        if row is None:
            return None
        conn.execute('''UPDATE application_messages
                        SET email_status = 'sending', email_claimed_at = ?
                        WHERE message_id = ?''', (now, row['message_id']))
        conn.commit()
        return dict(row)


def message_exists(message_id):
    with closing(_message_connection()) as conn:
        return conn.execute('SELECT 1 FROM application_messages WHERE message_id = ?',
                            (message_id,)).fetchone() is not None


def queue_message_email_retry(application_id, message_id, sender_net_id):
    """Requeue only a failed email for a message owned by this sender."""
    with closing(_message_connection()) as conn:
        cursor = conn.execute('''
            UPDATE application_messages
            SET email_status = 'pending', email_claimed_at = NULL
            WHERE application_id = ? AND message_id = ? AND sender_net_id = ?
              AND email_status = 'failed'
        ''', (application_id, message_id, sender_net_id))
        conn.commit()
        return cursor.rowcount == 1


def delete_application_message(application_id, message_id, sender_net_id):
    """Remove one message only when its sender requests deletion."""
    with closing(_message_connection()) as conn:
        cursor = conn.execute('''
            DELETE FROM application_messages
            WHERE application_id = ? AND message_id = ? AND sender_net_id = ?
        ''', (application_id, message_id, sender_net_id))
        conn.commit()
        return cursor.rowcount == 1


def finish_message_email(message_id, sent):
    with closing(_message_connection()) as conn:
        conn.execute('''
            UPDATE application_messages SET email_status = ?, email_claimed_at = NULL
            WHERE message_id = ? AND email_status = 'sending'
        ''', ('sent' if sent else 'failed', message_id))
        conn.commit()


def _ensure_ai_usage_tables(conn):
    """Create cache and rate-limit storage for existing and fresh databases."""
    if is_postgres(conn):
        return
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS ai_result_cache (
            cache_key TEXT PRIMARY KEY,
            operation TEXT NOT NULL,
            user_net_id TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ai_cache_user_operation
            ON ai_result_cache(user_net_id, operation);
        CREATE TABLE IF NOT EXISTS ai_rate_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_net_id TEXT NOT NULL,
            operation TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ai_rate_user_operation_time
            ON ai_rate_events(user_net_id, operation, created_at);
        CREATE TABLE IF NOT EXISTS genai_description_comparisons (
            comparison_id TEXT PRIMARY KEY,
            faculty_net_id TEXT NOT NULL,
            approach_a TEXT NOT NULL,
            approach_b TEXT NOT NULL,
            description_a TEXT NOT NULL,
            description_b TEXT NOT NULL,
            preferred TEXT,
            created_at INTEGER NOT NULL,
            voted_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_genai_comparison_faculty
            ON genai_description_comparisons(faculty_net_id, created_at DESC);
    ''')


def get_cached_ai_result(cache_key):
    """Return a previously generated AI result, or None on a cache miss."""
    with closing(connect(_DATABASE_URL, timeout=10.0)) as conn:
        _ensure_ai_usage_tables(conn)
        row = conn.execute(
            'SELECT result_json FROM ai_result_cache WHERE cache_key = ?',
            (cache_key,),
        ).fetchone()
    return json.loads(row[0]) if row else None


def cache_ai_result(cache_key, operation, user_net_id, result):
    """Persist one structured AI result, replacing an identical cache key."""
    with closing(connect(_DATABASE_URL, timeout=10.0)) as conn:
        _ensure_ai_usage_tables(conn)
        conn.execute('''
            INSERT INTO ai_result_cache
                (cache_key, operation, user_net_id, result_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                result_json = excluded.result_json,
                created_at = excluded.created_at
        ''', (
            cache_key, operation, user_net_id,
            json.dumps(result, ensure_ascii=False), int(time.time()),
        ))
        conn.commit()


def consume_ai_rate_limit(user_net_id, operation, limit, window_seconds):
    """Atomically consume one AI request allowance.

    Returns ``(allowed, retry_after_seconds)``. Cached requests should bypass
    this function so they neither cost tokens nor consume user allowance.
    """
    now = int(time.time())
    cutoff = now - window_seconds
    with closing(connect(_DATABASE_URL, timeout=10.0)) as conn:
        _ensure_ai_usage_tables(conn)
        conn.execute('BEGIN IMMEDIATE')
        if is_postgres(conn):
            conn.execute('SELECT pg_advisory_xact_lock(hashtext(?), hashtext(?))',
                         (user_net_id, operation))
        conn.execute(
            'DELETE FROM ai_rate_events WHERE created_at <= ?', (cutoff,)
        )
        rows = conn.execute('''
            SELECT created_at FROM ai_rate_events
            WHERE user_net_id = ? AND operation = ? AND created_at > ?
            ORDER BY created_at ASC
        ''', (user_net_id, operation, cutoff)).fetchall()
        if len(rows) >= limit:
            conn.commit()
            retry_after = max(1, rows[0][0] + window_seconds - now)
            return False, retry_after
        conn.execute('''
            INSERT INTO ai_rate_events (user_net_id, operation, created_at)
            VALUES (?, ?, ?)
        ''', (user_net_id, operation, now))
        conn.commit()
    return True, 0


def create_description_comparison(
    comparison_id, faculty_net_id, approach_a, approach_b,
    description_a, description_b,
):
    """Persist the hidden approach-to-screen-slot mapping for one comparison."""
    with closing(connect(_DATABASE_URL, timeout=10.0)) as conn:
        _ensure_ai_usage_tables(conn)
        conn.execute('''
            INSERT INTO genai_description_comparisons
                (comparison_id, faculty_net_id, approach_a, approach_b,
                 description_a, description_b, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (
            comparison_id, faculty_net_id, approach_a, approach_b,
            description_a, description_b, int(time.time()),
        ))
        conn.commit()


def get_description_comparison(comparison_id, faculty_net_id):
    """Return a comparison only to the faculty member who created it."""
    with closing(connect(_DATABASE_URL, timeout=10.0)) as conn:
        _ensure_ai_usage_tables(conn)
        row = conn.execute('''
            SELECT comparison_id, approach_a, approach_b, description_a,
                   description_b, preferred
            FROM genai_description_comparisons
            WHERE comparison_id = ? AND faculty_net_id = ?
        ''', (comparison_id, faculty_net_id)).fetchone()
    if not row:
        return None
    return {
        "comparison_id": row[0],
        "approach_a": row[1],
        "approach_b": row[2],
        "description_a": row[3],
        "description_b": row[4],
        "preferred": row[5],
    }


def mark_description_preference(comparison_id, faculty_net_id, preferred):
    """Finalize a comparison vote once, after Analytics accepts the outcome."""
    with closing(connect(_DATABASE_URL, timeout=10.0)) as conn:
        _ensure_ai_usage_tables(conn)
        cur = conn.execute('''
            UPDATE genai_description_comparisons
            SET preferred = ?, voted_at = ?
            WHERE comparison_id = ? AND faculty_net_id = ? AND preferred IS NULL
        ''', (preferred, int(time.time()), comparison_id, faculty_net_id))
        conn.commit()
        return cur.rowcount == 1

"""
Database access module for Labs at Yale.

This module provides helper functions to retrieve data from PostgreSQL
database. It includes functions for fetching faculty, lab, and fellowship information,
optionally filtered by a search query.

Functions:
    - get_faculty_information(q=None)
    - get_labs_information(q=None)
    - get_fellowship_information(q=None)
"""

def get_faculty_information(q = None):
    """
       Retrieve faculty information from the database.

       Args:
           q (str, optional): A search query string. If provided, results will be filtered
               by matching against faculty email, department, first name, or last name.
               The search is case-insensitive and supports partial matches.

       Returns:
           list[Faculty]: A list of `Faculty` objects containing:
               - net_id
               - first_name
               - last_name
               - email
               - department
       """
    faculty = []
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        query = """
        SELECT 
            users.net_id, 
            users.first_name, 
            users.last_name, 
            users.email, 
            faculty.department
        FROM users
        JOIN faculty 
            ON users.net_id = faculty.net_id
        WHERE role = 'faculty'
        """
        params = []
        if q != None: 
            query += ''' AND (
            LOWER(users.email) LIKE ?
            OR LOWER(faculty.department) LIKE ?
            OR LOWER(users.first_name) LIKE ?
            OR LOWER(users.last_name) LIKE ?)
            '''

            w = f"%{q.lower()}%"
    
            params = [w, w, w, w]
            cur.execute(query, params)
        else:
            cur.execute(query)
        result = cur.fetchall()

        for r in result:
            f = Faculty(r[0], r[1], r[2], r[3], r[4])
            faculty.append(f)

    return faculty

def get_labs_information(q = None):
    """
        Retrieve lab information from the database.

        Args:
            q (str, optional): A search query string. If provided, results will be filtered
                by matching against lab name, email, department, location, description,
                or faculty name. The search is case-insensitive and supports partial matches.

        Returns:
            list[Labs]: A list of `Labs` objects containing:
                - lab_num
                - lab_name
                - faculty_name
                - email
                - department
                - description
                - website
                - location
        """
    labs = []
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        query = '''SELECT l.lab_num , l.lab_name,
         (u.first_name || ' ' || u.last_name) AS faculty_name, u.email, f.department,
         l.description, l.website, l.location
            FROM labs l
                JOIN faculty f 
                    ON l.faculty_net_id=f.net_id 
                JOIN Users u 
                    ON f.net_id=u.net_id
                '''
        
        params = []
        if q != None: 
            query += '''
            WHERE LOWER(l.lab_name) LIKE ?
            OR LOWER(u.email) LIKE ?
            OR LOWER(f.department) LIKE ?
            OR LOWER(l.location) LIKE ?

            OR LOWER(l.description) LIKE ?
            OR LOWER(u.first_name || ' ' || u.last_name) LIKE ?

            '''

            w = f"%{q.lower()}%"
    
            params = [w, w, w, w, w, w]
            cur.execute(query, params)
        else:
            cur.execute(query)
        result = cur.fetchall()

        for r in result:
            # print(r)
            l = Labs(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7])
            labs.append(l)

    return labs

def get_fellowship_information(q = None):
    """
        Retrieve fellowship information from the database.

        Args:
            q (str, optional): A search query string. If provided, results will be filtered
                by matching against fellowship name, description, class years, lab name,
                or faculty name. The search is case-insensitive and supports partial matches.

        Returns:
            list[Fellowship]: A list of `Fellowship` objects containing:
                - fellowship_id
                - name
                - lab_name
                - faculty_name
                - class_years
                - description
                - deadline
                - stipend
        """
    fellowship = []
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        query = '''SELECT f.fellowship_id, f.name, l.lab_name, 
        (u.first_name || ' ' || u.last_name) AS faculty_name, 
        f.class_years, f.description, f.deadline, f.stipend,
        COUNT(a.application_id) AS application_count, l.website
         FROM fellowships f 
        JOIN Labs l 
            ON f.lab_num=l.lab_num
        JOIN Users u
            ON l.faculty_net_id=u.net_id
        LEFT JOIN Applications a
            ON f.fellowship_id = a.fellowship_id
        '''

        params = []
        if q != None: 
            query += '''
            WHERE LOWER(f.name) LIKE ?
            OR LOWER(f.description) LIKE ?
            OR LOWER(f.class_years) LIKE ?
            OR LOWER(l.lab_name) LIKE ?
            OR LOWER(u.first_name || ' ' || u.last_name) LIKE ?

            '''

            w = f"%{q.lower()}%"
            params = [w, w, w, w, w]
        query += '''
              GROUP BY
                  f.fellowship_id,
                  f.name,
                  l.lab_name,
                  faculty_name,
                  f.class_years,
                  f.description,
                  f.deadline,
                  f.stipend,
                  l.website
              '''
        cur.execute(query, params)
        result = cur.fetchall()
        for r in result:
            f = Fellowship(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9])
            fellowship.append(f)
    return fellowship


def get_user_by_netid_password(q=[]):
    user = None
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        if q != [] and len(q) == 2:
            query = '''SELECT u.net_id, u.first_name, 
            u.last_name, u.email, u.role, u.password_hash 
            FROM Users u
            WHERE u.net_id = ?'''
            net_id, password = q
            params = [net_id]
            cur.execute(query, params)
            result = cur.fetchall()
            if len(result) != 1:
                return None
            else:
                net_id, first_name, last_name, email, role, stored_hash= result[0]
                if check_password_hash(stored_hash, password):
                    user = AuthUser(net_id=net_id, first_name=first_name, last_name=last_name, email=email, role=role)
                    return user
                else:
                    return None
        else:
            return None



def get_user_by_netid(q):
    user = None
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        if q and len(q) == 1:
            query = '''SELECT u.net_id, u.first_name, 
            u.last_name, u.email, u.role, u.password_hash 
            FROM Users u
            WHERE u.net_id = ?'''
            net_id = q[0]
            params = [net_id]
            cur.execute(query, params)
            result = cur.fetchall()
            if result:
                result = result[0]
                user = AuthUser(net_id=result[0], first_name=result[1], last_name=result[2], email=result[3], role=result[4])
                return user
            else:
                return None


def get_user_by_email(q):
    user = None
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        if q and len(q) == 1:
            query = '''SELECT u.net_id, u.first_name, 
            u.last_name, u.email, u.role, u.password_hash 
            FROM Users u
            WHERE u.email = ?'''
            email = q[0]
            params = [email]
            cur.execute(query, params)
            result = cur.fetchall()
            if result:
                result = result[0]
                user = AuthUser(net_id=result[0], first_name=result[1], last_name=result[2], email=result[3], role=result[4])
                return user
            else:
                return None


def get_student_academic_info(student_net_id):
    """Return the student's major and class year for eligibility filtering."""
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            SELECT major,
                   COALESCE(
                       academic_standing,
                       CASE CAST(class_year AS TEXT)
                           WHEN '2029' THEN 'Freshman'
                           WHEN '2028' THEN 'Sophomore'
                           WHEN '2027' THEN 'Junior'
                           WHEN '2026' THEN 'Senior'
                       END,
                       CAST(class_year AS TEXT)
                   )
            FROM students
            WHERE net_id = ?
        ''', (student_net_id,))
        row = cur.fetchone()
    if not row:
        return None
    standing = row[1]
    return {
        'major': row[0],
        'academic_standing': standing,
        'standing_display': "Master’s" if standing == 'Masters' else standing,
    }


def get_eligible_fellowship_ids(student_net_id):
    """Return fellowships whose minimum standing is met by the student."""
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            SELECT f.fellowship_id
            FROM fellowships f
            JOIN students s ON s.net_id = ?
            WHERE CASE COALESCE(
                    s.academic_standing,
                    CASE CAST(s.class_year AS TEXT)
                        WHEN '2029' THEN 'Freshman'
                        WHEN '2028' THEN 'Sophomore'
                        WHEN '2027' THEN 'Junior'
                        WHEN '2026' THEN 'Senior'
                    END
                )
                    WHEN 'Freshman' THEN 1
                    WHEN 'Sophomore' THEN 2
                    WHEN 'Junior' THEN 3
                    WHEN 'Senior' THEN 4
                    WHEN 'Masters' THEN 5
                    ELSE 0
                  END >= COALESCE(f.minimum_standing_rank, 1)
        ''', (student_net_id,))
        return [row[0] for row in cur.fetchall()]


def get_fellowships_by_faculty(faculty_net_id):
    """
    Retrieve all fellowships for a given faculty along with faculty name.

    Args:
        faculty_net_id (str): Faculty's net ID.

    Returns:
        List[FacultyFellowship]: List of fellowship objects with faculty info.
    """
    fellowships = []

    query = '''
        SELECT f.fellowship_id, f.name, l.lab_name,
               (u.first_name || ' ' || u.last_name) AS faculty_name,
               f.class_years, f.description, f.deadline, f.stipend, l.website
        FROM fellowships f
        JOIN labs l ON f.lab_num = l.lab_num
        JOIN faculty fac ON l.faculty_net_id = fac.net_id
        JOIN users u ON fac.net_id = u.net_id
        WHERE l.faculty_net_id = ?
        ORDER BY f.deadline DESC
    '''

    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute(query, (faculty_net_id,))
        results = cur.fetchall()

        for r in results:
            fellowship = Fellowship(
                r[0],
                r[1],
                r[2],
                r[3],
                r[4],
                r[5],
                r[6],
                r[7],
                0,
                r[8]
            )
            fellowships.append(fellowship)

    return fellowships


# get applicant by faculty id and fellowship id
def get_fellowship_applicants(faculty_net_id, fellowship_id):
    """
    Retrieve all student applications for a specific fellowship of a faculty member.

    Args:
        faculty_net_id (str): Net ID of the faculty.
        fellowship_id (int): ID of the fellowship.

    Returns:
        List[Applicant]: List of student applications.
    """
    applicants = []

    query = '''
        SELECT a.application_id, s.net_id, su.first_name, su.last_name, su.email,
               s.major, COALESCE(s.academic_standing, CAST(s.class_year AS TEXT)),
               a.status, a.applied_at, a.questions
        FROM applications a
        JOIN students s ON a.student_net_id = s.net_id
        JOIN users su ON s.net_id = su.net_id
        JOIN fellowships f ON a.fellowship_id = f.fellowship_id
        JOIN labs l ON f.lab_num = l.lab_num
        WHERE f.fellowship_id = ? 
          AND l.faculty_net_id = ?
        ORDER BY a.applied_at DESC
    '''

    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute(query, (fellowship_id, faculty_net_id))
        results = cur.fetchall()

        for r in results:
            applicant = Applicant(
                application_id=r[0],
                student_net_id=r[1],
                student_first_name=r[2],
                student_last_name=r[3],
                email=r[4],
                major=r[5],
                class_year=r[6],
                status=r[7],
                applied_at=r[8],
                questions=r[9]
            )
            applicants.append(applicant)

    return applicants


def update_application_status(application_id, faculty_net_id, status):
    """Set the first faculty decision for an application owned by that faculty member."""
    if status not in {'accepted', 'rejected'}:
        return False

    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            UPDATE applications
            SET status = ?
            WHERE application_id = ?
              AND status = 'applied'
              AND fellowship_id IN (
                  SELECT f.fellowship_id
                  FROM fellowships f
                  JOIN labs l ON f.lab_num = l.lab_num
                  WHERE l.faculty_net_id = ?
              )
        ''', (status, application_id, faculty_net_id))
        conn.commit()
        return cur.rowcount == 1


def get_application_decision_details(application_id, faculty_net_id):
    """Return email details for an application owned by the faculty member."""
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            SELECT a.status, student.first_name, student.email,
                   f.name, l.lab_name
            FROM applications a
            JOIN users student ON a.student_net_id = student.net_id
            JOIN fellowships f ON a.fellowship_id = f.fellowship_id
            JOIN labs l ON f.lab_num = l.lab_num
            WHERE a.application_id = ?
              AND l.faculty_net_id = ?
        ''', (application_id, faculty_net_id))
        row = cur.fetchone()

    if not row:
        return None

    return {
        'status': row[0],
        'student_first_name': row[1],
        'student_email': row[2],
        'fellowship_name': row[3],
        'lab_name': row[4],
    }


# get fellowship by id
def get_fellowship_by_id(fellowship_id):
    """
    Retrieve a single fellowship from the database by its ID.

    Args:
        fellowship_id (int): The ID of the fellowship.

    Returns:
        Fellowship | None: A `Fellowship` object if found, else None.
    """
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        query = '''
            SELECT f.fellowship_id, f.name, l.lab_name, 
                   (u.first_name || ' ' || u.last_name) AS faculty_name, 
                   f.class_years, f.description, f.deadline, f.stipend, l.website
            FROM fellowships f
            JOIN Labs l ON f.lab_num = l.lab_num
            JOIN Users u ON l.faculty_net_id = u.net_id
            WHERE f.fellowship_id = ?
        '''

        cur.execute(query, (fellowship_id,))
        r = cur.fetchone()

        if r:
            return Fellowship(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], 0, r[8])
        else:
            return None


def get_student_applications(student_net_id):
    """
    Retrieve all applications submitted by a student, including fellowship details.

    Args:
        student_net_id (str): Net ID of the student.

    Returns:
        list[Application]: List of `Application` objects. Empty list if none found.
    """
    applications = []

    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        query = '''
            SELECT f.fellowship_id, f.name, l.lab_name,
                   (u.first_name || ' ' || u.last_name) AS faculty_name,
                   f.class_years, f.description, f.deadline, f.stipend,
                   a.application_id, a.status, a.applied_at, a.questions
            FROM applications a
            JOIN fellowships f ON a.fellowship_id = f.fellowship_id
            JOIN Labs l ON f.lab_num = l.lab_num
            JOIN Users u ON l.faculty_net_id = u.net_id
            WHERE a.student_net_id = ?
            ORDER BY a.applied_at DESC
        '''

        cur.execute(query, (student_net_id,))
        results = cur.fetchall()

        for r in results:
            app = Application(
                application_id=r[8],
                student_net_id=student_net_id,
                fellowship_id=r[0],
                fellowship_name=r[1],
                lab_name=r[2],
                faculty_name=r[3],
                class_years=r[4],
                description=r[5],
                deadline=r[6],
                stipend=r[7],
                status=r[9],
                applied_at=r[10],
                questions=r[11]
            )
            applications.append(app)

    return applications


def get_student_resume(student_net_id):
    """
    Retrieve resume data and filename for a student
    Args:
        student_net_id: Net ID of the student
    Returns:
        dict: Contains 'data' (BLOB), 'filename' (str), and 'uploaded_at' (str), or None if no resume
    """
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        query = '''
            SELECT resume_data, resume_filename, resume_uploaded_at
            FROM students
            WHERE net_id = ?
        '''

        cur.execute(query, (student_net_id,))
        result = cur.fetchone()
        if result and result[0]:  
            return {
                'data': result[0],
                'filename': result[1],
                'uploaded_at': result[2]
            }
        return None

def update_student_resume(student_net_id, resume_data, resume_filename):
    """
    Update or insert a student's resume.
    Args:
        student_net_id: Net ID of the student
        resume_data : PDF file data
        resume_filename : Original filename
    Returns:
        bool: True if successful, False otherwise.
    """
    from datetime import datetime

    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()

        try:
            cur.execute('''
                UPDATE students
                SET resume_data = ?, resume_filename = ?, resume_uploaded_at = ?
                WHERE net_id = ?
            ''', (resume_data, resume_filename, datetime.now().isoformat(), student_net_id))

            conn.commit()
            return True
        except Exception as e:
            print(f"Error updating resume: {e}")
            return False

def save_fellowship(student_net_id, fellowship_id):
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        try:
            cur.execute('''
                INSERT INTO saved_fellowships (student_net_id, fellowship_id)
                VALUES (?, ?)
            ''', (student_net_id, fellowship_id))
            conn.commit()
            return True
        except Exception:
            return False

def unsave_fellowship(student_net_id, fellowship_id):
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            DELETE FROM saved_fellowships
            WHERE student_net_id = ? AND fellowship_id = ?
        ''', (student_net_id, fellowship_id))
        conn.commit()
        return True

def get_saved_fellowship_ids(student_net_id):
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            SELECT fellowship_id FROM saved_fellowships
            WHERE student_net_id = ?
            ORDER BY saved_at DESC
        ''', (student_net_id,))
        return [row[0] for row in cur.fetchall()]

def get_applied_fellowships(student_net_id):
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
        SELECT fellowship_id FROM applications
            WHERE student_net_id = ?
            ORDER BY applied_at DESC
        ''', (student_net_id,))
        return [row[0] for row in cur.fetchall()]

def is_fellowship_saved(student_net_id, fellowship_id):
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        cur.execute('''
            SELECT 1 FROM saved_fellowships
            WHERE student_net_id = ? AND fellowship_id = ?
        ''', (student_net_id, fellowship_id))
        return cur.fetchone() is not None

def get_saved_fellowships(student_net_id):
    fellowships = []
    with closing(connect(_DATABASE_URL)) as conn:
        cur = conn.cursor()
        query = '''SELECT fellowships.fellowship_id, fellowships.name, Labs.lab_name,
                (Users.first_name || ' ' || Users.last_name) AS faculty_name,
                fellowships.class_years, fellowships.description, fellowships.deadline, fellowships.stipend,
                COUNT(Applications.application_id) AS application_count, Labs.website
            FROM saved_fellowships
            JOIN fellowships ON saved_fellowships.fellowship_id = fellowships.fellowship_id
            JOIN Labs ON fellowships.lab_num = Labs.lab_num
            JOIN Users ON Labs.faculty_net_id = Users.net_id
            LEFT JOIN Applications ON fellowships.fellowship_id = Applications.fellowship_id
            WHERE saved_fellowships.student_net_id = ?
            GROUP BY
                fellowships.fellowship_id,
                fellowships.name,
                Labs.lab_name,
                faculty_name,
                fellowships.class_years,
                fellowships.description,
                fellowships.deadline,
                fellowships.stipend,
                Labs.website,
                saved_fellowships.saved_at
            ORDER BY saved_fellowships.saved_at DESC
        '''
        cur.execute(query, (student_net_id,))
        results = cur.fetchall()
        for r in results:
            f = Fellowship(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9])
            fellowships.append(f)
    return fellowships

# get the number of applications of a fellowship

def delete_application(fellowship_id, net_id):
    """
    Deletes an application from the database
    """ 
    try:
        with closing(connect(_DATABASE_URL)) as conn:
            cur = conn.cursor()
            cur.execute("""DELETE FROM applications
                           WHERE fellowship_id = ?
                             AND student_net_id = ?
                             AND status = 'applied'""",
                        (fellowship_id, net_id))
            conn.commit()
            return cur.rowcount == 1
    except Exception as e: 
        print(f"Error deleting application: {e}")
        return False

def delete_fellowship(fellowship_id):
    """
    Delete fellowship
    """
    try:
        with closing(connect(_DATABASE_URL)) as conn:
            cur = conn.cursor()
            cur.execute('DELETE FROM fellowships WHERE fellowship_id = ?', (fellowship_id,))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error deleting fellowship {fellowship_id}: {e}")
        return False

def subscribe_to_notifications(net_id):
    try:
        with closing(connect(_DATABASE_URL)) as conn:
            cur = conn.cursor()
            cur.execute('UPDATE students SET subscribed = 1 WHERE net_id = ?', (net_id,))
            if cur.rowcount == 0:
                cur.execute('INSERT INTO students (net_id, subscribed) VALUES (?, ?)', (net_id, 1))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error subscribing {net_id}: {e}")
        return False

def unsubscribe_from_notifications(net_id):
    try:
        with closing(connect(_DATABASE_URL)) as conn:
            cur = conn.cursor()
            cur.execute('UPDATE students SET subscribed = 0 WHERE net_id = ?', (net_id,))
            if cur.rowcount == 0:
                cur.execute('INSERT INTO students (net_id, subscribed) VALUES (?, ?)', (net_id, 0))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error unsubscribing {net_id}: {e}")
        return False

def is_subscribed(net_id):
    try:
        with closing(connect(_DATABASE_URL)) as conn:
            cur = conn.cursor()
            cur.execute('SELECT subscribed FROM students WHERE net_id = ?', (net_id,))
            r = cur.fetchone()
            if r:
                return bool(r[0])
            return False
    except Exception as e:
        print(f"Error checking subscription for {net_id}: {e}")
        return False

def get_notification_subscribers():
    try:
        with closing(connect(_DATABASE_URL)) as conn:
            cur = conn.cursor()
            cur.execute('''
                SELECT u.net_id, u.email
                FROM students s
                JOIN users u ON s.net_id = u.net_id
                WHERE s.subscribed = 1
            ''')
            return cur.fetchall()
    except Exception as e:
        print(f"Error fetching notification subscribers: {e}")
        return []
