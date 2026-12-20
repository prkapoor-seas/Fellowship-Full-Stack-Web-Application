"""Persistence and application authorization for faculty interview offers."""

import json
import uuid
import time
from contextlib import closing
from datetime import datetime, timezone

import database
import calendar_agent
from db_connection import is_postgres


def _connection():
    conn = database._message_connection()
    if not is_postgres(conn):
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS faculty_calendar_connections (
                faculty_net_id TEXT PRIMARY KEY, refresh_token_ciphertext TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_calendar_connections (
                user_net_id TEXT PRIMARY KEY, refresh_token_ciphertext TEXT NOT NULL,
                role TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS calendar_connection_health (
                user_net_id TEXT PRIMARY KEY, status TEXT NOT NULL,
                checked_at INTEGER, last_error TEXT
            );
            INSERT OR IGNORE INTO user_calendar_connections
                (user_net_id, refresh_token_ciphertext, role)
                SELECT faculty_net_id, refresh_token_ciphertext, 'faculty'
                FROM faculty_calendar_connections;
            CREATE TABLE IF NOT EXISTS interview_assistant_requests (
                application_id INTEGER PRIMARY KEY, faculty_net_id TEXT NOT NULL,
                plan_json TEXT NOT NULL, status TEXT NOT NULL,
                error_text TEXT, processing_started_at INTEGER, offer_id TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS interview_previews (
                application_id INTEGER PRIMARY KEY, faculty_net_id TEXT NOT NULL,
                generation TEXT NOT NULL, form_json TEXT NOT NULL,
                result_json TEXT, status TEXT NOT NULL, error_text TEXT,
                created_at_epoch INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS interview_offers (
                offer_id TEXT PRIMARY KEY, application_id INTEGER NOT NULL,
                faculty_net_id TEXT NOT NULL, slots_json TEXT NOT NULL,
                zone_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'offered',
                selected_index INTEGER, calendar_event_id TEXT,
                cancel_requested_by TEXT,
                booking_started_at INTEGER,
                expires_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
        ''')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(interview_offers)')}
        if 'cancel_requested_by' not in columns:
            conn.execute('ALTER TABLE interview_offers ADD COLUMN cancel_requested_by TEXT')
        if 'expires_at' not in columns:
            conn.execute('ALTER TABLE interview_offers ADD COLUMN expires_at TEXT')
    return conn


def save_connection(user_net_id, ciphertext, role='faculty'):
    if role not in ('student', 'faculty'):
        raise ValueError('Invalid calendar role')
    with closing(_connection()) as conn:
        conn.execute('''INSERT INTO user_calendar_connections
            (user_net_id, refresh_token_ciphertext, role) VALUES (?, ?, ?)
            ON CONFLICT (user_net_id) DO UPDATE SET
            refresh_token_ciphertext = excluded.refresh_token_ciphertext,
            role = excluded.role''',
            (user_net_id, ciphertext, role))
        conn.execute('''INSERT INTO calendar_connection_health
            (user_net_id, status, checked_at, last_error)
            VALUES (?, 'unchecked', NULL, NULL)
            ON CONFLICT (user_net_id) DO UPDATE SET
            status = 'unchecked', checked_at = NULL, last_error = NULL''',
            (user_net_id,))
        conn.commit()


def get_connection(user_net_id):
    with closing(_connection()) as conn:
        row = conn.execute('''SELECT refresh_token_ciphertext
            FROM user_calendar_connections WHERE user_net_id = ?''',
            (user_net_id,)).fetchone()
        return row['refresh_token_ciphertext'] if row else None


def disconnect(user_net_id):
    with closing(_connection()) as conn:
        conn.execute('DELETE FROM user_calendar_connections WHERE user_net_id = ?',
                     (user_net_id,))
        conn.execute('DELETE FROM calendar_connection_health WHERE user_net_id = ?',
                     (user_net_id,))
        conn.execute('DELETE FROM faculty_calendar_connections WHERE faculty_net_id = ?',
                     (user_net_id,))
        conn.commit()


def connection_health(user_net_id):
    with closing(_connection()) as conn:
        row = conn.execute('''SELECT status, checked_at, last_error
            FROM calendar_connection_health WHERE user_net_id = ?''',
            (user_net_id,)).fetchone()
        return dict(row) if row else None


def pending_cancellations_for_user(user_net_id):
    """List only interviews in this person's applications."""
    with closing(_connection()) as conn:
        rows = conn.execute('''SELECT o.offer_id, o.application_id,
                                   f.name AS fellowship_name
            FROM interview_offers o
            JOIN applications a ON a.application_id = o.application_id
            JOIN fellowships f ON f.fellowship_id = a.fellowship_id
            JOIN labs l ON l.lab_num = f.lab_num
            WHERE o.status = 'cancel_pending'
              AND (a.student_net_id = ? OR l.faculty_net_id = ?)
            ORDER BY o.created_at DESC''', (user_net_id, user_net_id)).fetchall()
        return [dict(row) for row in rows]


def pending_cancellations():
    """Find cancellations whose queue entry might have been lost during a crash."""
    with closing(_connection()) as conn:
        rows = conn.execute('''SELECT offer_id, application_id, faculty_net_id
            FROM interview_offers WHERE status = 'cancel_pending' ''').fetchall()
        return [dict(row) for row in rows]


def rejected_booked_offers():
    """Recover a rejection that raced with a worker finishing a booking."""
    with closing(_connection()) as conn:
        rows = conn.execute('''SELECT o.offer_id, o.application_id, o.faculty_net_id
            FROM interview_offers o
            JOIN applications a ON a.application_id = o.application_id
            WHERE o.status = 'booked' AND a.status = 'rejected' ''').fetchall()
        return [dict(row) for row in rows]


def request_preview(application_id, faculty_net_id, form):
    """Replace the faculty's previous draft and return a generation guard."""
    generation = uuid.uuid4().hex
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, faculty_net_id, lock=True)
        if (not conversation or conversation['faculty_net_id'] != faculty_net_id
                or conversation['status'] in ('accepted', 'rejected')):
            return None
        _expire_offers(conn, application_id)
        active = conn.execute('''SELECT 1 FROM interview_offers
            WHERE application_id = ? AND status IN
                ('offered','booking','booked','cancel_pending') LIMIT 1''',
            (application_id,)).fetchone()
        if active:
            return None
        conn.execute('''INSERT INTO interview_previews
            (application_id, faculty_net_id, generation, form_json,
             result_json, status, error_text, created_at_epoch)
            VALUES (?, ?, ?, ?, NULL, 'pending', NULL, ?)
            ON CONFLICT (application_id) DO UPDATE SET
            faculty_net_id = excluded.faculty_net_id,
            generation = excluded.generation, form_json = excluded.form_json,
            result_json = NULL, status = 'pending', error_text = NULL,
            created_at_epoch = excluded.created_at_epoch''',
            (application_id, faculty_net_id, generation, json.dumps(form), int(time.time())))
        conn.commit()
    return generation


def get_preview(application_id, faculty_net_id):
    with closing(_connection()) as conn:
        conversation = database._conversation(conn, application_id, faculty_net_id)
        if not conversation or conversation['faculty_net_id'] != faculty_net_id:
            return None
        row = conn.execute('''SELECT generation, form_json, result_json,
                                   status, error_text, created_at_epoch
            FROM interview_previews WHERE application_id = ? AND faculty_net_id = ?''',
            (application_id, faculty_net_id)).fetchone()
        if not row:
            return None
        return dict(row, form=json.loads(row['form_json']),
                    result=json.loads(row['result_json']) if row['result_json'] else None)


def claim_preview(application_id, faculty_net_id, generation):
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT form_json FROM interview_previews
            WHERE application_id = ? AND faculty_net_id = ? AND generation = ?
              AND status IN ('pending', 'processing')'''
            + (' FOR UPDATE' if is_postgres(conn) else ''),
            (application_id, faculty_net_id, generation)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE interview_previews SET status = 'processing' WHERE application_id = ?",
                     (application_id,))
        conn.commit()
        return json.loads(row['form_json'])


def finish_preview(application_id, generation, result=None, error=None):
    with closing(_connection()) as conn:
        conn.execute('''UPDATE interview_previews SET status = ?, result_json = ?,
            error_text = ? WHERE application_id = ? AND generation = ?''',
            ('failed' if error else 'ready', json.dumps(result) if result else None,
             str(error)[:500] if error else None, application_id, generation))
        conn.commit()


def clear_preview(application_id, faculty_net_id, generation=None):
    with closing(_connection()) as conn:
        conn.execute('''DELETE FROM interview_previews
            WHERE application_id = ? AND faculty_net_id = ?
              AND (? IS NULL OR generation = ?)''',
            (application_id, faculty_net_id, generation, generation))
        conn.commit()


def claim_connection_check():
    """Check each connection daily, and recover an abandoned check."""
    now = int(time.time())
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT c.user_net_id, c.refresh_token_ciphertext
            FROM user_calendar_connections c
            LEFT JOIN calendar_connection_health h ON h.user_net_id = c.user_net_id
            WHERE h.user_net_id IS NULL
               OR (h.status = 'checking' AND h.checked_at < ?)
               OR (h.status != 'checking' AND (h.checked_at IS NULL OR h.checked_at < ?))
            ORDER BY h.checked_at LIMIT 1'''
            + (' FOR UPDATE OF c SKIP LOCKED' if is_postgres(conn) else ''),
            (now - 180, now - 86400)).fetchone()
        if row is None:
            return None
        conn.execute('''INSERT INTO calendar_connection_health
            (user_net_id, status, checked_at, last_error)
            VALUES (?, 'checking', ?, NULL)
            ON CONFLICT (user_net_id) DO UPDATE SET
            status = 'checking', checked_at = excluded.checked_at''',
            (row['user_net_id'], now))
        conn.commit()
        return dict(row)


def finish_connection_check(user_net_id, status, error=None):
    if status not in ('ok', 'reconnect_required', 'temporary_error'):
        raise ValueError('Invalid calendar health status')
    with closing(_connection()) as conn:
        conn.execute('''UPDATE calendar_connection_health
            SET status = ?, checked_at = ?, last_error = ?
            WHERE user_net_id = ? AND status = 'checking' ''',
            (status, int(time.time()), str(error)[:500] if error else None,
             user_net_id))
        conn.commit()


def offers_for_application(application_id, user_net_id):
    with closing(_connection()) as conn:
        if database._conversation(conn, application_id, user_net_id) is None:
            return None
        _expire_offers(conn, application_id)
        rows = conn.execute('''SELECT offer_id, slots_json, zone_name, status,
                                    selected_index, calendar_event_id, cancel_requested_by,
                                    booking_started_at, created_at, expires_at
            FROM interview_offers WHERE application_id = ? ORDER BY created_at DESC''',
            (application_id,)).fetchall()
        conn.commit()
        return [dict(row, slots=json.loads(row['slots_json'])) for row in rows]


def _expire_offers(conn, application_id):
    now = datetime.now(timezone.utc)
    rows = conn.execute('''SELECT offer_id, slots_json, expires_at
        FROM interview_offers WHERE application_id = ? AND status = 'offered' ''',
        (application_id,)).fetchall()
    for row in rows:
        starts = [datetime.fromisoformat(slot['start'])
                  for slot in json.loads(row['slots_json'])]
        deadline = (datetime.fromisoformat(row['expires_at'])
                    if row['expires_at'] else None)
        if (deadline and deadline <= now) or not starts or max(starts) <= now:
            conn.execute("UPDATE interview_offers SET status = 'expired' WHERE offer_id = ? AND status = 'offered'",
                         (row['offer_id'],))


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


def create_offer(application_id, faculty_net_id, slots, zone_name, message,
                 preview_generation=None):
    """Create the offer and student message together under the application lock."""
    offer_id = uuid.uuid4().hex
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, faculty_net_id, lock=True)
        if not conversation or conversation['faculty_net_id'] != faculty_net_id:
            return None
        if conversation['status'] in ('accepted', 'rejected'):
            return False
        if preview_generation is not None:
            preview = conn.execute('''SELECT 1 FROM interview_previews
                WHERE application_id = ? AND faculty_net_id = ?
                  AND generation = ? AND status = 'ready' ''',
                (application_id, faculty_net_id, preview_generation)).fetchone()
            if not preview:
                return False
        _expire_offers(conn, application_id)
        if not slots:
            return False
        existing = conn.execute('''SELECT 1 FROM interview_offers
            WHERE application_id = ? AND status IN ('offered','booking','booked','cancel_pending') LIMIT 1''',
            (application_id,)).fetchone()
        if existing:
            return False
        now = datetime.now(timezone.utc)
        expiry = min(now.timestamp() + 48 * 3600,
                     max(datetime.fromisoformat(slot['start']).timestamp()
                         for slot in slots) - 5 * 60)
        if expiry <= now.timestamp():
            return False
        conn.execute('''INSERT INTO interview_offers
            (offer_id, application_id, faculty_net_id, slots_json, zone_name,
             created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)''',
            (offer_id, application_id, faculty_net_id, json.dumps(slots), zone_name,
             now.strftime('%Y-%m-%d %H:%M:%S.%f'),
             datetime.fromtimestamp(expiry, timezone.utc).isoformat()))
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
        if conversation['status'] in ('accepted', 'rejected'):
            return False
        _expire_offers(conn, application_id)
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
        if conversation['status'] in ('accepted', 'rejected'):
            return False
        _expire_offers(conn, application_id)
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
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT application_id, faculty_net_id, slots_json,
                                   selected_index, zone_name FROM interview_offers
            WHERE offer_id = ? AND status = 'booking' ''', (offer_id,)).fetchone()
        if not row:
            raise ValueError('Interview booking is no longer pending.')
        conversation = database._conversation(
            conn, row['application_id'], row['faculty_net_id'], lock=True)
        slot = json.loads(row['slots_json'])[row['selected_index']]
        scheduled_time = calendar_agent.format_slot(slot, row['zone_name'])
        conn.execute('''UPDATE interview_offers SET status = 'booked',
            calendar_event_id = ?, booking_started_at = NULL
            WHERE offer_id = ? AND status = 'booking' ''', (event_id, offer_id))
        conn.execute('''UPDATE interview_offers SET status = 'cancelled'
            WHERE application_id = ? AND offer_id != ? AND status = 'offered' ''',
            (row['application_id'], offer_id))
        conn.execute('''INSERT INTO application_messages
            (application_id, sender_net_id, recipient_net_id, body, email_status)
            VALUES (?, ?, ?, ?, 'skipped')''',
            (row['application_id'], conversation['student_net_id'],
             conversation['faculty_net_id'],
             f'{conversation["student_name"]} accepted an interview time for '
             f'{conversation["fellowship_name"]}: {scheduled_time}.'))
        conn.commit()


def release_slot(offer_id):
    with closing(_connection()) as conn:
        conn.execute('''UPDATE interview_offers SET status = 'offered',
            selected_index = NULL, booking_started_at = NULL
            WHERE offer_id = ? AND status = 'booking' ''', (offer_id,))
        conn.commit()


def cancel_unconfirmed_booking(offer_id):
    """Finish cleanup when a final rejection raced with an in-flight booking."""
    with closing(_connection()) as conn:
        conn.execute('''UPDATE interview_offers SET status = 'cancelled',
            booking_started_at = NULL WHERE offer_id = ? AND status = 'booking' ''',
            (offer_id,))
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
        body = ('The interview was cancelled because this application was rejected. '
                'The conversation is closed.' if conversation['status'] == 'rejected' else
                'The scheduled interview was cancelled.' if conversation['status'] == 'accepted' else
                'The scheduled interview was cancelled. Faculty can propose new times.')
        conn.execute('''INSERT INTO application_messages
            (application_id, sender_net_id, recipient_net_id, body, email_status)
            VALUES (?, ?, ?, ?, ?)''',
            (application_id, actor, recipient, body,
             'skipped' if actor == conversation['student_net_id'] else 'pending'))
        conn.commit()
        return True


def assistant_request(application_id, user_net_id):
    with closing(_connection()) as conn:
        if database._conversation(conn, application_id, user_net_id) is None:
            return None
        row = conn.execute('''SELECT application_id, faculty_net_id, plan_json,
                                   status, error_text, offer_id
            FROM interview_assistant_requests WHERE application_id = ?''',
            (application_id,)).fetchone()
        return dict(row, plan=json.loads(row['plan_json'])) if row else None


def save_assistant_request(application_id, user_net_id, plan):
    """Store one authorized, structured faculty plan for a conversation."""
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conversation = database._conversation(conn, application_id, user_net_id, lock=True)
        if not conversation:
            return None
        if conversation['status'] in ('accepted', 'rejected'):
            return False
        _expire_offers(conn, application_id)
        active = conn.execute('''SELECT 1 FROM interview_offers WHERE application_id = ?
            AND status IN ('offered','booking','booked','cancel_pending') LIMIT 1''',
            (application_id,)).fetchone()
        if active:
            return False
        invitation = (
            f'I would like to schedule an interview for {conversation["fellowship_name"]}. '
            'Please open this conversation in Messages and select "Connect my calendar". '
            'The scheduling assistant will use your Busy times to find options that work for both of us.'
        )
        conn.execute('''INSERT INTO interview_assistant_requests
            (application_id, faculty_net_id, plan_json, status, error_text,
             processing_started_at, offer_id)
            VALUES (?, ?, ?, 'waiting_student', NULL, NULL, NULL)
            ON CONFLICT (application_id) DO UPDATE SET
            plan_json = excluded.plan_json, status = 'waiting_student',
            error_text = NULL, processing_started_at = NULL, offer_id = NULL,
            updated_at = CURRENT_TIMESTAMP''',
            (application_id, conversation['faculty_net_id'], json.dumps(plan)))
        student_connected = conn.execute('''SELECT 1 FROM user_calendar_connections
            WHERE user_net_id = ?''', (conversation['student_net_id'],)).fetchone()
        previous_invitation = conn.execute('''SELECT 1 FROM application_messages
            WHERE application_id = ? AND sender_net_id = ? AND recipient_net_id = ?
              AND body = ? LIMIT 1''',
            (application_id, conversation['faculty_net_id'],
             conversation['student_net_id'], invitation)).fetchone()
        if (user_net_id == conversation['faculty_net_id']
                and not student_connected and not previous_invitation):
            conn.execute('''INSERT INTO application_messages
                (application_id, sender_net_id, recipient_net_id, body, email_status)
                VALUES (?, ?, ?, ?, 'pending')''',
                (application_id, conversation['faculty_net_id'],
                 conversation['student_net_id'], invitation))
        conn.commit()
        return True


def claim_assistant_request(application_id):
    """Claim one proposal attempt, avoiding duplicate sends across workers."""
    with closing(_connection()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT plan_json, status, processing_started_at,
                                   faculty_net_id FROM interview_assistant_requests
            WHERE application_id = ?''', (application_id,)).fetchone()
        if not row:
            return None
        if row['status'] == 'processing' and (
                row['processing_started_at'] is None
                or time.time() - row['processing_started_at'] < 60):
            return None
        if row['status'] not in ('waiting_student', 'needs_attention', 'processing'):
            return None
        conversation = database._conversation(
            conn, application_id, row['faculty_net_id'], lock=True)
        if not conversation or conversation['status'] in ('accepted', 'rejected'):
            return None
        _expire_offers(conn, application_id)
        active = conn.execute('''SELECT offer_id FROM interview_offers
            WHERE application_id = ? AND status IN ('offered','booking','booked','cancel_pending')
            LIMIT 1''', (application_id,)).fetchone()
        if active:
            conn.execute('''UPDATE interview_assistant_requests SET status = 'offered',
                offer_id = ?, error_text = NULL, processing_started_at = NULL
                WHERE application_id = ?''', (active['offer_id'], application_id))
            conn.commit()
            return None
        conn.execute('''UPDATE interview_assistant_requests
            SET status = 'processing', processing_started_at = ?, error_text = NULL,
                updated_at = CURRENT_TIMESTAMP WHERE application_id = ?''',
            (int(time.time()), application_id))
        conn.commit()
        return {'plan': json.loads(row['plan_json']), 'conversation': conversation}


def finish_assistant_request(application_id, offer_id=None, error=None):
    with closing(_connection()) as conn:
        conn.execute('''UPDATE interview_assistant_requests
            SET status = ?, offer_id = ?, error_text = ?,
                processing_started_at = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE application_id = ? AND status = 'processing' ''',
            ('offered' if offer_id else 'needs_attention', offer_id, error,
             application_id))
        conn.commit()
