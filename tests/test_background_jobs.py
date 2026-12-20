"""Durable external work and actionable calendar connection monitoring."""

from datetime import date, datetime, timedelta, timezone

from cryptography.fernet import Fernet

import background_jobs
import calendar_agent
import calendar_store
import calendar_worker
import database
import fellowship
from tests.test_application_messages import _create_database, _csrf, _login


def _database(tmp_path, monkeypatch):
    path = tmp_path / 'background.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))


def test_job_is_deduplicated_and_manual_retry_releases_backoff(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    background_jobs.enqueue('calendar_cancel:offer1', 'calendar_cancel', {'offer_id': 'offer1'})
    background_jobs.enqueue('calendar_cancel:offer1', 'calendar_cancel', {'offer_id': 'other'})
    first = background_jobs.claim_next()
    assert first['payload'] == {'offer_id': 'offer1'}
    assert background_jobs.claim_next() is None
    background_jobs.finish(first['job_key'], 'Google unavailable')
    assert background_jobs.claim_next() is None
    assert background_jobs.retry(first['job_key']) is True
    second = background_jobs.claim_next()
    assert second['attempts'] == 0
    background_jobs.finish(second['job_key'])
    assert background_jobs.status(first['job_key'])['status'] == 'done'
    assert background_jobs.retry(first['job_key']) is False


def test_expired_google_authorization_is_visible_and_reconnect_resets_it(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    calendar_store.save_connection('faculty1', 'old-token')

    def expired(*_args, **_kwargs):
        raise calendar_agent.CalendarReconnectRequired('Reconnect Google Calendar.')

    monkeypatch.setattr(calendar_agent, 'access_token', expired)
    assert calendar_worker.check_next_calendar_connection() is True
    assert calendar_store.connection_health('faculty1')['status'] == 'reconnect_required'
    _login(client, monkeypatch, 'faculty1', 'faculty')
    assert b'Reconnect Google Calendar' in client.get('/messages').data

    calendar_store.save_connection('faculty1', 'new-token')
    assert calendar_store.connection_health('faculty1')['status'] == 'unchecked'
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *_a, **_kw: 'access')
    monkeypatch.setattr(calendar_agent, 'calendar_ids', lambda *_a, **_kw: ['primary'])
    assert calendar_worker.check_next_calendar_connection() is True
    assert calendar_store.connection_health('faculty1')['status'] == 'ok'


def test_busy_booking_fails_in_worker_and_returns_offer_to_student(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Interview?')
    calendar_store.save_connection('faculty1', 'encrypted-token')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *_a, **_kw: 'access')
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_a: None)
    monkeypatch.setattr(calendar_worker.calendar_assistant, 'shared_busy',
                        lambda *_a, **_kw: [(start, start + timedelta(minutes=30))])
    monkeypatch.setattr(calendar_agent, 'create_event',
                        lambda *_a: (_ for _ in ()).throw(AssertionError('Busy event booked')))
    _login(client, monkeypatch, 'student1', 'student')
    response = client.post(f'/messages/100/interviews/{offer_id}/book',
                           data={'csrf_token': _csrf(client), 'slot_index': '0'},
                           follow_redirects=True)
    assert b'Booking queued' in response.data
    assert calendar_worker.run_next_job() is True
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'offered'
    assert background_jobs.status(f'calendar_book:{offer_id}')['status'] == 'failed'
    assert b'no longer free' in client.get('/messages/100').data


def test_acceptance_email_is_sent_by_worker_after_request(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(fellowship, 'send_acceptance_email',
                        lambda details: calls.append(details['student_email']) or True)
    _login(client, monkeypatch, 'faculty1', 'faculty')
    response = client.post('/faculty/applications/100/decision',
                           data={'source': 'messages', 'decision': 'accepted',
                                 'csrf_token': _csrf(client)},
                           follow_redirects=True)
    assert b'Acceptance email queued' in response.data
    assert calls == []
    assert calendar_worker.run_next_job() is True
    assert calls == ['alex@yale.edu']
    assert background_jobs.status('acceptance_email:100')['status'] == 'done'


def test_rejection_cleans_up_event_created_during_pending_booking(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Interview?')
    calendar_store.save_connection('faculty1', 'encrypted-token')
    _login(client, monkeypatch, 'student1', 'student')
    client.post(f'/messages/100/interviews/{offer_id}/book',
                data={'csrf_token': _csrf(client), 'slot_index': '0'})
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'booking'

    event = {'id': offer_id, 'start': {'dateTime': slot['start']},
             'end': {'dateTime': slot['end']},
             'attendees': [{'email': 'alex@yale.edu'}]}
    deleted = []
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *_a, **_kw: 'access')
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_a: event)
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *_a: deleted.append(offer_id))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    client.post('/faculty/applications/100/decision',
                data={'source': 'messages', 'decision': 'rejected',
                      'csrf_token': _csrf(client)})
    assert calendar_worker.run_next_job() is True
    assert deleted == [offer_id]
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'


def test_google_invalid_grant_requires_reconnection(monkeypatch):
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'secret')
    token = calendar_agent.cipher().encrypt(b'refresh-token').decode()

    class ExpiredResponse:
        status_code = 400

        def json(self):
            return {'error': 'invalid_grant'}

    monkeypatch.setattr(calendar_agent.requests, 'post',
                        lambda *_a, **_kw: ExpiredResponse())
    try:
        calendar_agent.access_token(token)
    except calendar_agent.CalendarReconnectRequired as error:
        assert 'Reconnect Google Calendar' in str(error)
    else:
        raise AssertionError('An invalid refresh token must require reconnection')


def test_manual_preview_uses_worker_and_ignores_older_generation(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI',
                       'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    calendar_store.save_connection('faculty1',
                                   calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *_a, **_kw: 'access')
    calls = []
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda *_a, **_kw: calls.append('checked') or [])
    _login(client, monkeypatch, 'faculty1', 'faculty')
    first_day = date.today() + timedelta(days=2)
    while first_day.weekday() >= 5:
        first_day += timedelta(days=1)
    first = first_day.isoformat()
    form = {'csrf_token': _csrf(client), 'start_date': first,
            'end_date': first, 'duration': '30',
            'zone_name': 'America/New_York'}
    client.post('/messages/100/interviews/preview', data=form)
    client.post('/messages/100/interviews/preview', data=form)
    assert calls == []
    assert calendar_worker.run_next_job() is True
    assert calendar_store.get_preview(100, 'faculty1')['status'] == 'pending'
    assert calendar_worker.run_next_job() is True
    assert calls == ['checked']
    assert calendar_store.get_preview(100, 'faculty1')['status'] == 'ready'


def test_worker_recovers_cancellation_when_request_lost_its_job(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Interview?')
    calendar_store.claim_slot(100, offer_id, 'student1', 0)
    calendar_store.finish_booking(offer_id, offer_id)
    calendar_store.save_connection('faculty1', 'encrypted-token')
    calendar_store.begin_cancellation(100, offer_id, 'faculty1')
    assert background_jobs.status(f'calendar_cancel:{offer_id}') is None
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *_a, **_kw: 'access')
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_a: None)
    calendar_worker.recover_missing_cancellations()
    assert background_jobs.status(f'calendar_cancel:{offer_id}')['status'] == 'pending'
    assert calendar_worker.run_next_job() is True
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'


def test_password_reset_worker_uses_public_origin_without_request_context(
        tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    monkeypatch.setenv('APP_BASE_URL', 'https://labs.example.org')
    monkeypatch.setenv('SMTP_EMAIL', 'sender@example.org')
    monkeypatch.setenv('SMTP_PASSWORD', 'test-password')
    delivered = []

    class SMTP:
        def __init__(self, *_args, **_kwargs):
            pass

        def starttls(self):
            pass

        def login(self, *_args):
            pass

        def sendmail(self, _sender, recipient, message):
            delivered.append((recipient, message))

        def quit(self):
            pass

    monkeypatch.setattr(fellowship.smtplib, 'SMTP', SMTP)
    background_jobs.enqueue('password_reset_email:test', 'password_reset_email',
                            {'email': 'alex@yale.edu'})
    assert calendar_worker.run_next_job() is True
    assert delivered[0][0] == 'alex@yale.edu'
    assert 'https://labs.example.org/reset/' in delivered[0][1]


def test_worker_recovers_rejected_booked_interview(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Interview?')
    calendar_store.claim_slot(100, offer_id, 'student1', 0)
    calendar_store.finish_booking(offer_id, offer_id)
    calendar_store.save_connection('faculty1', 'encrypted-token')
    assert database.update_application_status(100, 'faculty1', 'rejected') is True
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *_a, **_kw: 'access')
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_a: None)
    calendar_worker.recover_missing_cancellations()
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancel_pending'
    assert calendar_worker.run_next_job() is True
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'
