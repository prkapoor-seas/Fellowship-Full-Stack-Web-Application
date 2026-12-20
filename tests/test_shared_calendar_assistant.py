from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import calendar_agent
import calendar_assistant
import calendar_worker
import calendar_store
import database
from tests.test_application_messages import _create_database, _csrf, _login


def _database(tmp_path, monkeypatch):
    path = tmp_path / 'shared-calendar.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    return path


def _google_config(monkeypatch):
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI',
                       'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', 'test-key')


def test_student_connects_read_only_and_assistant_proposes_without_ai(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    _google_config(monkeypatch)
    calendar_store.save_connection('faculty1', 'faculty-token')
    monkeypatch.setattr(calendar_agent, 'exchange_code', lambda *args: 'student-token')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda encrypted, *args, **kwargs: encrypted)
    queries = []
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda token, *args: queries.append(token) or [])
    monkeypatch.setattr(calendar_agent, 'interpret_request',
                        lambda *args: (_ for _ in ()).throw(AssertionError('No LLM required')))
    monkeypatch.setattr(calendar_agent, 'draft_offer',
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('No LLM required')))

    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    response = client.post('/messages/100/assistant/setup', data={
        'csrf_token': token, 'duration': '30', 'slot_count': '3',
        'days_ahead': '7', 'zone_name': 'America/New_York'},
        follow_redirects=True)
    assert b'Waiting for the student to connect' in response.data
    assert calendar_store.offers_for_application(100, 'faculty1') == []
    invite = database.get_application_conversation(100, 'faculty1')['messages'][-1]
    assert 'Connect my calendar' in invite['body']
    assert invite['recipient_net_id'] == 'student1'
    assert invite['email_status'] == 'skipped'
    client.post('/messages/100/assistant/setup', data={
        'csrf_token': token, 'duration': '45', 'slot_count': '3',
        'days_ahead': '7', 'zone_name': 'America/New_York'})
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 1

    _login(client, monkeypatch, 'student1', 'student')
    auth = client.get('/calendar/connect?application_id=100')
    scope = parse_qs(urlsplit(auth.location).query)['scope'][0].split()
    assert scope == list(calendar_agent.STUDENT_SCOPES)
    assert 'https://www.googleapis.com/auth/calendar.events' not in scope
    with client.session_transaction() as session:
        state = session['calendar_oauth_state']
    connected = client.get(f'/calendar/callback?state={state}&code=student-code',
                           follow_redirects=True)
    assert connected.status_code == 200
    assert b'Available choices' not in connected.data
    assert calendar_worker.run_next_job() is True
    assert b'Available choices' in client.get('/messages/100').data
    assert set(queries[:2]) == {'faculty-token', 'student-token'}
    assert calendar_store.get_connection('student1') == 'student-token'
    assert calendar_store.assistant_request(100, 'student1')['status'] == 'offered'
    offer = calendar_store.offers_for_application(100, 'student1')[0]
    assert len(offer['slots']) == 3
    assert offer['expires_at']
    conversation = database.get_application_conversation(100, 'student1')
    assert 'Scheduling assistant for Casey Faculty' in conversation['messages'][-1]['body']
    assert conversation['messages'][-1]['email_status'] == 'skipped'


def test_later_faculty_message_updates_waiting_assistant_duration(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    calendar_store.save_connection('faculty1', 'faculty-token')
    calendar_store.save_connection('student1', 'student-token', 'student')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda encrypted, *args, **kwargs: encrypted)
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args, **kwargs: [])
    assert calendar_store.save_assistant_request(100, 'faculty1', {
        'duration': 30, 'slot_count': 3, 'days_ahead': 7,
        'zone_name': 'America/New_York', 'duration_context_message_id': 0})
    database.create_application_message(100, 'faculty1',
                                        'Let us make this a 45-minute interview.')
    assert calendar_assistant.propose_for_participant(100, 'student1') is None
    offer = calendar_store.offers_for_application(100, 'student1')[0]
    slot = offer['slots'][0]
    assert (datetime.fromisoformat(slot['end'])
            - datetime.fromisoformat(slot['start'])).total_seconds() == 45 * 60
    message = database.get_application_conversation(100, 'student1')['messages'][-1]
    assert 'Interview length: 45 minutes.' in message['body']
    assert message['email_status'] == 'skipped'


def test_shared_busy_excludes_student_calendar_times(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    calendar_store.save_connection('faculty1', 'faculty-token')
    calendar_store.save_connection('student1', 'student-token', 'student')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda encrypted, *args, **kwargs: encrypted)
    def busy(token, begin, end, timeout):
        if token == 'student-token':
            eastern = calendar_agent.ZoneInfo('America/New_York')
            first = datetime.now(eastern).date() + timedelta(days=1)
            start = datetime.combine(first, datetime.min.time(), eastern)
            return [(start.astimezone(timezone.utc),
                     (start + timedelta(days=1)).astimezone(timezone.utc))]
        return []
    monkeypatch.setattr(calendar_agent, 'busy_periods', busy)
    assert calendar_store.save_assistant_request(100, 'faculty1', {
        'duration': 30, 'slot_count': 3, 'days_ahead': 7,
        'zone_name': 'America/New_York'})
    assert calendar_assistant.propose_for_participant(100, 'faculty1') is None
    first = datetime.now(calendar_agent.ZoneInfo('America/New_York')).date() + timedelta(days=1)
    offers = calendar_store.offers_for_application(100, 'student1')
    assert all(datetime.fromisoformat(slot['start']).astimezone(
        calendar_agent.ZoneInfo('America/New_York')).date() != first
        for slot in offers[0]['slots'])


def test_expired_offer_unblocks_new_proposal(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'First offer')
    with database._message_connection() as conn:
        conn.execute('UPDATE interview_offers SET expires_at = ? WHERE offer_id = ?',
                     ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                      offer_id))
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'expired'
    assert calendar_store.claim_slot(100, offer_id, 'student1', 0) is None
    assert calendar_store.create_offer(100, 'faculty1', [slot],
                                       'America/New_York', 'Fresh offer')


def test_student_reschedules_booked_meeting_with_shared_times(
        client, tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    calendar_store.save_connection('faculty1', 'faculty-token')
    calendar_store.save_connection('student1', 'student-token', 'student')
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    old_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                         'America/New_York', 'Original time')
    calendar_store.claim_slot(100, old_id, 'student1', 0)
    calendar_store.finish_booking(old_id, old_id)
    event = {'id': old_id, 'start': {'dateTime': slot['start']},
             'end': {'dateTime': slot['end']},
             'attendees': [{'email': 'alex@yale.edu'}]}
    monkeypatch.setattr(calendar_agent, 'access_token', lambda encrypted, *args, **kwargs: encrypted)
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *args: event)
    deleted = []
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *args: deleted.append(args))
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    _login(client, monkeypatch, 'student1', 'student')
    token = _csrf(client)
    response = client.post(f'/messages/100/interviews/{old_id}/reschedule',
                           data={'csrf_token': token}, follow_redirects=True)
    assert response.status_code == 200
    assert calendar_worker.run_next_job() is True
    assert deleted == [('faculty-token', old_id)]
    statuses = [item['status'] for item in calendar_store.offers_for_application(100, 'student1')]
    assert statuses == ['offered', 'cancelled']
    messages = database.get_application_conversation(100, 'student1')['messages']
    assert messages[-2]['recipient_net_id'] == 'faculty1'
    assert messages[-2]['email_status'] == 'skipped'
    assert messages[-1]['recipient_net_id'] == 'student1'


def test_assistant_retries_when_no_shared_times(tmp_path, monkeypatch):
    _database(tmp_path, monkeypatch)
    calendar_store.save_connection('faculty1', 'faculty-token')
    calendar_store.save_connection('student1', 'student-token', 'student')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda encrypted, *args, **kwargs: encrypted)
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda token, begin, end, timeout: [(begin, end)])
    calendar_store.save_assistant_request(100, 'faculty1', {
        'duration': 30, 'slot_count': 3, 'days_ahead': 7,
        'zone_name': 'America/New_York'})
    assert 'No shared free times' in calendar_assistant.propose_for_participant(100, 'student1')
    assert calendar_store.assistant_request(100, 'student1')['status'] == 'needs_attention'
    assert calendar_store.offers_for_application(100, 'student1') == []
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    assert calendar_assistant.propose_for_participant(100, 'student1') is None
    assert calendar_store.assistant_request(100, 'student1')['status'] == 'offered'
