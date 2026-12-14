"""Persistence and application authorization for faculty interview offers."""

import json
import uuid
import time
from contextlib import closing
from datetime import datetime, timezone

import database
from db_connection import is_postgres


def _connection():
    conn = database._message_connection()
    if not is_postgres(conn):
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS faculty_calendar_connections (
                faculty_net_id TEXT PRIMARY KEY, refresh_token_ciphertext TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS interview_offers (
                offer_id TEXT PRIMARY KEY, application_id INTEGER NOT NULL,
                faculty_net_id TEXT NOT NULL, slots_json TEXT NOT NULL,
                zone_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'offered',
                selected_index INTEGER, calendar_event_id TEXT,
                cancel_requested_by TEXT,
                booking_started_at INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
        ''')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(interview_offers)')}
        if 'cancel_requested_by' not in columns:
            conn.execute('ALTER TABLE interview_offers ADD COLUMN cancel_requested_by TEXT')
    return conn


def save_connection(faculty_net_id, ciphertext):
    with closing(_connection()) as conn:
        conn.execute('''INSERT INTO faculty_calendar_connections
            (faculty_net_id, refresh_token_ciphertext) VALUES (?, ?)
            ON CONFLICT (faculty_net_id) DO UPDATE SET
            refresh_token_ciphertext = excluded.refresh_token_ciphertext''',
            (faculty_net_id, ciphertext))
        conn.commit()


def get_connection(faculty_net_id):
    with closing(_connection()) as conn:
        row = conn.execute('''SELECT refresh_token_ciphertext
            FROM faculty_calendar_connections WHERE faculty_net_id = ?''',
            (faculty_net_id,)).fetchone()
        return row['refresh_token_ciphertext'] if row else None


def disconnect(faculty_net_id):
    with closing(_connection()) as conn:
        conn.execute('DELETE FROM faculty_calendar_connections WHERE faculty_net_id = ?',
                     (faculty_net_id,))
        conn.commit()


def offers_for_application(application_id, user_net_id):
    with closing(_connection()) as conn:
        if database._conversation(conn, application_id, user_net_id) is None:
            return None
        rows = conn.execute('''SELECT offer_id, slots_json, zone_name, status,
                                    selected_index, calendar_event_id, cancel_requested_by,
                                    booking_started_at, created_at
            FROM interview_offers WHERE application_id = ? ORDER BY created_at DESC''',
            (application_id,)).fetchall()
        return [dict(row, slots=json.loads(row['slots_json'])) for row in rows]


def scheduling_state(offers):
    statuses = {offer['status'] for offer in offers or []}
    if 'booked' in statuses:
        return 'booked'
    if 'cancel_pending' in statuses:
        return 'cancel_pending'
    if 'booking' in statuses:
        return 'booking'
    if 'offered' in statuses:
        return 'offered'
    return 'ready'


def create_offer(application_id, faculty_net_id, slots, zone_name, message):
    """Create the offer and student message together under the application lock."""
    offer_id = uuid.uuid4().hex
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, faculty_net_id, lock=True)
        if not conversation or conversation['faculty_net_id'] != faculty_net_id:
            return None
        if conversation['status'] == 'rejected':
            return False
        existing = conn.execute('''SELECT 1 FROM interview_offers
            WHERE application_id = ? AND status IN ('offered','booking','booked','cancel_pending') LIMIT 1''',
            (application_id,)).fetchone()
        if existing:
            return False
        conn.execute('''INSERT INTO interview_offers
            (offer_id, application_id, faculty_net_id, slots_json, zone_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?)''',
            (offer_id, application_id, faculty_net_id, json.dumps(slots), zone_name,
             datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')))
        conn.execute('''INSERT INTO application_messages
            (application_id, sender_net_id, recipient_net_id, body, email_status)
            VALUES (?, ?, ?, ?, 'pending')''',
            (application_id, faculty_net_id, conversation['student_net_id'], message))
        conn.commit()
    return offer_id


def decline_offer(application_id, offer_id, student_net_id, reason=''):
    """Decline an open offer and notify faculty in the application conversation."""
    reason = reason.strip()
    if len(reason) > 500:
        raise ValueError('Keep the note to 500 characters or fewer.')
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, student_net_id, lock=True)
        if not conversation or conversation['student_net_id'] != student_net_id:
            return None
        if conversation['status'] == 'rejected':
            return False
        row = conn.execute('''SELECT status FROM interview_offers
            WHERE application_id = ? AND offer_id = ? AND faculty_net_id = ?''',
            (application_id, offer_id, conversation['faculty_net_id'])).fetchone()
        if not row or row['status'] != 'offered':
            return False
        conn.execute("UPDATE interview_offers SET status = 'declined' WHERE offer_id = ?",
                     (offer_id,))
        body = ('Interview times declined. Please propose new times.'
                + (f' Note from student: {reason}' if reason else ''))
        conn.execute('''INSERT INTO application_messages
            (application_id, sender_net_id, recipient_net_id, body, email_status)
            VALUES (?, ?, ?, ?, 'skipped')''',
            (application_id, student_net_id, conversation['faculty_net_id'], body))
        conn.commit()
    return True


def claim_slot(application_id, offer_id, student_net_id, slot_index):
    """Only the applicant can claim one unbooked slot while the application is open."""
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, student_net_id, lock=True)
        if not conversation or conversation['student_net_id'] != student_net_id:
            return None
        if conversation['status'] == 'rejected':
            return False
        row = conn.execute('''SELECT offer_id, faculty_net_id, slots_json, zone_name,
                                   status, selected_index, booking_started_at
            FROM interview_offers WHERE application_id = ? AND offer_id = ?''',
            (application_id, offer_id)).fetchone()
        if not row or row['status'] not in ('offered', 'booking'):
            return None
        slots = json.loads(row['slots_json'])
        if slot_index < 0 or slot_index >= len(slots):
            return None
        recovering = row['status'] == 'booking'
        if recovering and (row['selected_index'] != slot_index
                           or not row['booking_started_at']
                           or time.time() - row['booking_started_at'] < 60):
            return None
        existing = conn.execute('''SELECT 1 FROM interview_offers
            WHERE application_id = ? AND offer_id != ?
              AND status IN ('booking','booked') LIMIT 1''',
            (application_id, offer_id)).fetchone()
        if existing:
            return None
        conn.execute('''UPDATE interview_offers
            SET status = 'booking', selected_index = ?, booking_started_at = ?
            WHERE offer_id = ? ''', (slot_index, int(time.time()), offer_id))
        conn.commit()
        return {'slot': slots[slot_index], 'faculty_net_id': row['faculty_net_id'],
                'student_email': conversation['student_email'],
                'fellowship_name': conversation['fellowship_name'],
                'zone_name': row['zone_name'], 'recovering': recovering}


def finish_booking(offer_id, event_id):
    with closing(_connection()) as conn:
        row = conn.execute('''SELECT application_id FROM interview_offers
            WHERE offer_id = ? AND status = 'booking' ''', (offer_id,)).fetchone()
        if not row:
            raise ValueError('Interview booking is no longer pending.')
        conn.execute('''UPDATE interview_offers SET status = 'booked',
            calendar_event_id = ?, booking_started_at = NULL
            WHERE offer_id = ? AND status = 'booking' ''', (event_id, offer_id))
        conn.execute('''UPDATE interview_offers SET status = 'cancelled'
            WHERE application_id = ? AND offer_id != ? AND status = 'offered' ''',
            (row['application_id'], offer_id))
        conn.commit()


def release_slot(offer_id):
    with closing(_connection()) as conn:
        conn.execute('''UPDATE interview_offers SET status = 'offered',
            selected_index = NULL, booking_started_at = NULL
            WHERE offer_id = ? AND status = 'booking' ''', (offer_id,))
        conn.commit()


def begin_cancellation(application_id, offer_id, user_net_id):
    """Lock a booked meeting before touching Google; safe to retry."""
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, user_net_id, lock=True)
        if not conversation:
            return None
        row = conn.execute('''SELECT status, selected_index, slots_json, zone_name,
                                   calendar_event_id, cancel_requested_by
            FROM interview_offers WHERE application_id = ? AND offer_id = ?''',
            (application_id, offer_id)).fetchone()
        if not row or row['status'] not in ('booked', 'cancel_pending'):
            return False
        if row['status'] == 'booked':
            conn.execute('''UPDATE interview_offers SET status = 'cancel_pending',
                cancel_requested_by = ? WHERE offer_id = ? AND status = 'booked' ''',
                (user_net_id, offer_id))
        conn.commit()
        return {'faculty_net_id': conversation['faculty_net_id'],
                'student_net_id': conversation['student_net_id'],
                'student_email': conversation['student_email'],
                'slot': json.loads(row['slots_json'])[row['selected_index']],
                'event_id': row['calendar_event_id'],
                'requested_by': row['cancel_requested_by'] or user_net_id}


def finish_cancellation(application_id, offer_id, user_net_id):
    """Close the meeting and notify the other participant exactly once."""
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, user_net_id, lock=True)
        if not conversation:
            return None
        row = conn.execute('''SELECT status, cancel_requested_by FROM interview_offers
            WHERE application_id = ? AND offer_id = ?''', (application_id, offer_id)).fetchone()
        if not row or row['status'] not in ('cancel_pending', 'cancelled'):
            return False
        if row['status'] == 'cancelled':
            return True
        actor = row['cancel_requested_by'] or user_net_id
        recipient = (conversation['faculty_net_id'] if actor == conversation['student_net_id']
                     else conversation['student_net_id'])
        conn.execute("UPDATE interview_offers SET status = 'cancelled' WHERE offer_id = ?",
                     (offer_id,))
        conn.execute('''INSERT INTO application_messages
            (application_id, sender_net_id, recipient_net_id, body, email_status)
            VALUES (?, ?, ?, ?, ?)''',
            (application_id, actor, recipient,
             'The scheduled interview was cancelled. Faculty can propose new times.',
             'skipped' if actor == conversation['student_net_id'] else 'pending'))
        conn.commit()
        return True
