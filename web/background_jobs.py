"""Durable, leased jobs for external calendar and acceptance-email calls."""

import json
import time
from contextlib import closing

import database
from db_connection import is_postgres


def _connection():
    conn = database._message_connection()
    if not is_postgres(conn):
        conn.execute('''CREATE TABLE IF NOT EXISTS external_jobs (
            job_key TEXT PRIMARY KEY, kind TEXT NOT NULL, payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
            run_after INTEGER NOT NULL DEFAULT 0, leased_at INTEGER,
            last_error TEXT, updated_at INTEGER NOT NULL
        )''')
        conn.execute('''CREATE INDEX IF NOT EXISTS idx_external_jobs_ready
                        ON external_jobs(status, run_after)''')
    return conn


def enqueue(job_key, kind, payload):
    if kind not in ('calendar_cancel', 'calendar_reconcile', 'calendar_reschedule',
                    'calendar_book', 'calendar_propose', 'calendar_preview',
                    'calendar_send_offer',
                    'acceptance_email',
                    'signup_email', 'password_reset_email', 'fellowship_email'):
        raise ValueError('Unsupported job kind')
    with closing(_connection()) as conn:
        conn.execute('''INSERT INTO external_jobs
            (job_key, kind, payload_json, status, run_after, updated_at)
            VALUES (?, ?, ?, 'pending', 0, ?)
            ON CONFLICT (job_key) DO NOTHING''',
            (job_key, kind, json.dumps(payload), int(time.time())))
        conn.commit()


def retry(job_key):
    with closing(_connection()) as conn:
        cursor = conn.execute('''UPDATE external_jobs
            SET status = 'pending', run_after = 0, leased_at = NULL,
                attempts = 0, last_error = NULL, updated_at = ?
            WHERE job_key = ? AND (status = 'failed'
                OR (status = 'pending' AND last_error IS NOT NULL)) ''',
            (int(time.time()), job_key))
        conn.commit()
        return cursor.rowcount == 1


def claim_next():
    now = int(time.time())
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT job_key, kind, payload_json, attempts
            FROM external_jobs
            WHERE (status = 'pending' AND run_after <= ?)
               OR (status = 'running' AND leased_at < ?)
            ORDER BY run_after, updated_at LIMIT 1'''
            + (' FOR UPDATE SKIP LOCKED' if is_postgres(conn) else ''),
            (now, now - 180)).fetchone()
        if not row:
            return None
        conn.execute('''UPDATE external_jobs
            SET status = 'running', leased_at = ?, attempts = attempts + 1,
                updated_at = ? WHERE job_key = ?''',
            (now, now, row['job_key']))
        conn.commit()
        return dict(row, payload=json.loads(row['payload_json']))


def finish(job_key, error=None, permanent=False):
    with closing(_connection()) as conn:
        if error:
            row = conn.execute('SELECT attempts FROM external_jobs WHERE job_key = ?',
                               (job_key,)).fetchone()
            attempts = row['attempts'] if row else 5
            status = 'failed' if permanent or attempts >= 5 else 'pending'
            delay = min(300, 10 * 2 ** min(attempts - 1, 5))
            conn.execute('''UPDATE external_jobs SET status = ?, run_after = ?,
                leased_at = NULL, last_error = ?, updated_at = ?
                WHERE job_key = ? AND status = 'running' ''',
                (status, int(time.time()) + delay, str(error)[:500],
                 int(time.time()), job_key))
        else:
            conn.execute('''UPDATE external_jobs SET status = 'done',
                leased_at = NULL, last_error = NULL, updated_at = ?
                WHERE job_key = ? AND status = 'running' ''',
                (int(time.time()), job_key))
        conn.commit()


def status(job_key):
    with closing(_connection()) as conn:
        row = conn.execute('''SELECT status, attempts, last_error FROM external_jobs
                              WHERE job_key = ?''', (job_key,)).fetchone()
        return dict(row) if row else None
