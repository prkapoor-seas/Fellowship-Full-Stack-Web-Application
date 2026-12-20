from datetime import date, datetime, timedelta, timezone
from contextlib import closing
import time

from cryptography.fernet import Fernet
from google import genai
import json
import requests

import calendar_agent
import calendar_store
import calendar_worker
import background_jobs
import database
import fellowship
from tests.test_application_messages import _create_database, _login, _csrf


def _run_preview(client, form):
    queued = client.post('/messages/100/interviews/preview', data=form,
                         follow_redirects=True)
    assert queued.status_code == 200
    assert b'Finding available interview times' in queued.data
    assert calendar_worker.run_next_job() is True
    return client.get('/messages/100')


def test_recent_faculty_message_sets_duration_for_both_scheduling_flows(
        client, tmp_path, monkeypatch):
    path = tmp_path / 'message-duration.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args: 'access-token')
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    database.create_application_message(100, 'faculty1',
                                        'Let us schedule a 45-minute interview.')
    _login(client, monkeypatch, 'faculty1', 'faculty')
    page = client.get('/messages/100').data
    assert b'data-interview-duration>45</span> minutes' in page
    assert b'<select name="duration">' not in page

    client.post('/messages/100/assistant/setup', data={
        'csrf_token': _csrf(client), 'duration': '15', 'slot_count': '3',
        'days_ahead': '7', 'zone_name': 'America/New_York'})
    assert calendar_store.assistant_request(100, 'faculty1')['plan']['duration'] == 45
    assert database.get_application_conversation(100, 'student1')['messages'][-1]['email_status'] == 'skipped'

    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    response = _run_preview(client, {
        'csrf_token': _csrf(client), 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '15',
        'zone_name': 'America/New_York'})
    assert response.status_code == 200
    assert calendar_store.get_preview(100, 'faculty1')['result']['duration'] == 45


def test_latest_faculty_duration_and_current_request_take_priority(tmp_path, monkeypatch):
    path = tmp_path / 'duration-priority.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    database.create_application_message(100, 'faculty1', 'Please plan a 30-minute interview.')
    database.create_application_message(100, 'student1', 'I would prefer 15 minutes.')
    database.create_application_message(100, 'faculty1', 'A 45 min meeting works for me.')
    conversation = database.get_application_conversation(100, 'faculty1')
    assert fellowship._preferred_interview_duration(conversation) == 45
    assert fellowship._preferred_interview_duration(
        conversation, 'Find slots for a 60-minute interview') == 60
    assert fellowship._preferred_interview_duration(
        conversation, suggested_duration='30') == 30


def test_assistant_spreads_free_slots_and_avoids_busy_time():
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    busy = [(datetime(2026, 12, 14, 14, tzinfo=timezone.utc),
             datetime(2026, 12, 14, 15, tzinfo=timezone.utc))]
    slots = calendar_agent.slots_for_window('2026-12-14', '2026-12-16', 30,
                                            'America/New_York', busy, now=now)
    assert len(slots) == 3
    assert len({slot['start'][:10] for slot in slots}) == 3
    assert datetime.fromisoformat(slots[0]['start']) >= busy[0][1]


def test_faculty_unavailable_dates_are_excluded_from_slots():
    instruction = ('Schedule based on student provided availability noting '
                   'I am not available on 22nd, 24th and 25th')
    excluded = calendar_agent.excluded_days_in_request(
        instruction, '2026-12-21', '2026-12-28')
    assert excluded == {'2026-12-22', '2026-12-24', '2026-12-25'}
    slots = calendar_agent.slots_for_window(
        '2026-12-21', '2026-12-28', 30, 'America/New_York', [],
        now=datetime(2026, 12, 20, tzinfo=timezone.utc), slot_count=10,
        excluded_dates=excluded)
    local_days = {datetime.fromisoformat(slot['start']).astimezone(
        calendar_agent.ZoneInfo('America/New_York')).date().isoformat() for slot in slots}
    assert not local_days & excluded
    assert local_days


def test_faculty_partial_day_unavailability_keeps_other_hours():
    instruction = 'I am not available on December 22 from 12 pm to 3 pm.'
    assert calendar_agent.excluded_days_in_request(
        instruction, '2026-12-22', '2026-12-22') == set()
    blocked = calendar_agent.unavailable_intervals_in_request(
        instruction, '2026-12-22', '2026-12-22', 'America/New_York')
    assert len(blocked) == 1
    slots = calendar_agent.slots_for_window(
        '2026-12-22', '2026-12-22', 30, 'America/New_York', blocked,
        now=datetime(2026, 12, 20, tzinfo=timezone.utc), slot_count=10)
    local_hours = [datetime.fromisoformat(slot['start']).astimezone(
        calendar_agent.ZoneInfo('America/New_York')).hour for slot in slots]
    assert any(hour < 12 for hour in local_hours)
    assert any(hour >= 15 for hour in local_hours)
    assert all(not 12 <= hour < 15 for hour in local_hours)


def test_ai_request_produces_validated_search_window(monkeypatch):
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    prompts = []
    class FakeModels:
        def generate_content(self, **kwargs):
            prompts.append(kwargs['contents'])
            return type('Result', (), {'text': json.dumps({
                'start_date': first.isoformat(),
                'end_date': first.isoformat(),
                'duration': 45,
                'slot_count': 3,
            })})()
    class FakeClient:
        models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(genai, 'Client', lambda **kwargs: FakeClient())
    assert calendar_agent.interpret_request('offer interviews tomorrow',
                                             'America/New_York', 45) == (
        first.isoformat(), first.isoformat(), 45, 3)
    assert 'Use 45 minutes if the request does not specify a length' in prompts[0]


def test_next_week_is_rolling_and_explicit_five_slots_are_honored(monkeypatch):
    class FakeModels:
        def generate_content(self, **kwargs):
            assert 'from today through seven days from today' in kwargs['contents']
            return type('Result', (), {'text': json.dumps({
                'start_date': '2026-12-21', 'end_date': '2026-12-25',
                'duration': 30, 'slot_count': 3,
            })})()

    class FakeClient:
        models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(genai, 'Client', lambda **kwargs: FakeClient())
    today = datetime.now(calendar_agent.ZoneInfo('America/New_York')).date()
    start, end, duration, count = calendar_agent.interpret_request(
        'Fine me 5 interview slots in the next week for a 30 minute interview',
        'America/New_York')
    assert (start, end, duration, count) == (
        today.isoformat(), (today + timedelta(days=7)).isoformat(), 30, 5)


def test_stated_start_date_narrows_next_week_window(monkeypatch):
    assert calendar_agent.requested_start_date(
        'Find me 5 interview slots starting December 15 in the next week',
        date(2026, 12, 14)) == date(2026, 12, 15)
    today = datetime.now(calendar_agent.ZoneInfo('America/New_York')).date()
    stated_start = today + timedelta(days=1)

    class FakeModels:
        def generate_content(self, **kwargs):
            assert 'explicit start narrows the rolling window' in kwargs['contents']
            return type('Result', (), {'text': json.dumps({
                'start_date': today.isoformat(),
                'end_date': (today + timedelta(days=7)).isoformat(),
                'duration': 30, 'slot_count': 5,
            })})()

    class FakeClient:
        models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(genai, 'Client', lambda **kwargs: FakeClient())
    instruction = (f'Find me 5 interview slots starting {stated_start:%B} '
                   f'{stated_start.day} in the next week')
    start, end, duration, count = calendar_agent.interpret_request(
        instruction, 'America/New_York')
    assert (start, end, duration, count) == (
        stated_start.isoformat(), (today + timedelta(days=7)).isoformat(), 30, 5)
    slots = calendar_agent.slots_for_window(start, end, duration,
                                            'America/New_York', [], slot_count=count)
    assert len(slots) == 5
    assert all(datetime.fromisoformat(slot['start']).astimezone(
        calendar_agent.ZoneInfo('America/New_York')).date() >= stated_start for slot in slots)


def test_slot_count_controls_available_times():
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    slots = calendar_agent.slots_for_window('2026-12-14', '2026-12-20', 30,
                                            'America/New_York', [], now=now, slot_count=5)
    assert len(slots) == 5
    assert len({slot['start'][:10] for slot in slots}) == 5


def test_student_availability_windows_respect_hours_and_busy_events():
    windows = [
        {'date': '2026-12-16', 'start_time': '12:00', 'end_time': '17:00'},
        {'date': '2026-12-17', 'start_time': '15:00', 'end_time': '17:00'},
        {'date': '2026-12-21', 'start_time': '10:30', 'end_time': '17:00'},
    ]
    eastern = calendar_agent.ZoneInfo('America/New_York')
    busy_start = datetime(2026, 12, 16, 12, tzinfo=eastern).astimezone(timezone.utc)
    busy = [(busy_start, busy_start + timedelta(minutes=30))]
    slots = calendar_agent.slots_for_student_windows(
        windows, 30, 'America/New_York', busy,
        now=datetime(2026, 12, 14, tzinfo=timezone.utc), slot_count=5)
    assert len(slots) == 5
    local = [datetime.fromisoformat(slot['start']).astimezone(eastern) for slot in slots]
    assert [item.date().isoformat() for item in local[:3]] == [
        '2026-12-16', '2026-12-17', '2026-12-21']
    assert local[0].hour == 12 and local[0].minute == 30
    assert local[1].hour == 15
    assert local[2].hour == 10 and local[2].minute == 30
    assert all(not (datetime.fromisoformat(slot['start']) < busy[0][1]
                    and datetime.fromisoformat(slot['end']) > busy[0][0]) for slot in slots)
    for slot in slots:
        start = datetime.fromisoformat(slot['start']).astimezone(eastern)
        end = datetime.fromisoformat(slot['end']).astimezone(eastern)
        matching = next(window for window in windows if window['date'] == start.date().isoformat())
        assert start.time().strftime('%H:%M') >= matching['start_time']
        assert end.time().strftime('%H:%M') <= matching['end_time']


def test_student_offered_early_evening_and_weekend_hours_are_fallbacks():
    windows = [
        {'date': '2026-12-16', 'start_time': '07:00', 'end_time': '08:00'},
        {'date': '2026-12-17', 'start_time': '18:00', 'end_time': '19:00'},
        {'date': '2026-12-19', 'start_time': '11:00', 'end_time': '12:00'},
    ]
    eastern = calendar_agent.ZoneInfo('America/New_York')
    busy_start = datetime(2026, 12, 16, 7, tzinfo=eastern).astimezone(timezone.utc)
    busy = [(busy_start, busy_start + timedelta(minutes=30))]
    slots = calendar_agent.slots_for_student_windows(
        windows, 30, 'America/New_York', busy,
        now=datetime(2026, 12, 14, tzinfo=timezone.utc), slot_count=3)
    local = [datetime.fromisoformat(slot['start']).astimezone(eastern) for slot in slots]
    assert [(slot.date().isoformat(), slot.hour, slot.minute) for slot in local] == [
        ('2026-12-16', 7, 30), ('2026-12-17', 18, 0), ('2026-12-19', 11, 0)]
    assert all(not calendar_agent.standard_interview_hours(
        datetime.fromisoformat(slot['start']), datetime.fromisoformat(slot['end']),
        'America/New_York') for slot in slots)
    assert calendar_agent.slots_for_student_windows(
        windows, 30, 'America/New_York', busy,
        now=datetime(2026, 12, 14, tzinfo=timezone.utc), slot_count=3,
        excluded_dates={'2026-12-17'})[1]['start'] == slots[2]['start']


def test_student_slots_prefer_standard_hours_then_use_stated_fallback():
    windows = [
        {'date': '2026-12-16', 'start_time': '08:00', 'end_time': '10:00'},
        {'date': '2026-12-17', 'start_time': '18:00', 'end_time': '19:00'},
    ]
    slots = calendar_agent.slots_for_student_windows(
        windows, 30, 'America/New_York', [],
        now=datetime(2026, 12, 14, tzinfo=timezone.utc), slot_count=3)
    assert [calendar_agent.standard_interview_hours(
        datetime.fromisoformat(slot['start']), datetime.fromisoformat(slot['end']),
        'America/New_York') for slot in slots] == [True, True, False]


def test_student_note_analyzer_uses_eastern_time_and_structured_windows(monkeypatch):
    future = date.today() + timedelta(days=2)
    note = 'December 16 from 12 pm to 5 pm, Dec 17 post 3 pm EST and December 21 post 10:30 am.'
    prompts = []

    class FakeModels:
        def generate_content(self, **kwargs):
            prompts.append(kwargs['contents'])
            return type('Result', (), {'text': json.dumps({'windows': [
                {'date': future.isoformat(), 'start_time': '12:00', 'end_time': '17:00'},
            ]})})()

    class FakeClient:
        models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(genai, 'Client', lambda **kwargs: FakeClient())
    zone, windows = calendar_agent.analyze_student_availability(note, 'America/Chicago')
    assert zone == 'America/New_York'
    assert windows == [{'date': future.isoformat(), 'start_time': '12:00', 'end_time': '17:00'}]
    assert 'Student messages:' in prompts[0]
    assert 'Post 3 pm' in prompts[0] or '"Post 3 pm"' in prompts[0]
    assert 'Preserve explicitly stated morning, evening, and weekend' in prompts[0]


def test_later_student_correction_removes_unavailable_hours(monkeypatch):
    future = date.today() + timedelta(days=2)
    note = (f'Message 1: I am free {future:%B} {future.day} from noon to 5 pm.\n\n'
            f'Message 2: Actually I am unavailable {future:%B} {future.day} from 12 to 3 pm.')
    prompts = []

    class FakeModels:
        def generate_content(self, **kwargs):
            prompts.append(kwargs['contents'])
            return type('Result', (), {'text': json.dumps({
                'windows': [{'date': future.isoformat(), 'start_time': '12:00', 'end_time': '17:00'}],
                'unavailable_windows': [{'date': future.isoformat(), 'start_time': '12:00',
                                         'end_time': '15:00'}],
            })})()

    class FakeClient:
        models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(genai, 'Client', lambda **kwargs: FakeClient())
    zone, windows = calendar_agent.analyze_student_availability(note, 'America/New_York')
    assert zone == 'America/New_York'
    assert windows == [{'date': future.isoformat(), 'start_time': '15:00', 'end_time': '17:00'}]
    assert 'Later corrections override earlier' in prompts[0]


def test_interview_draft_states_length_and_ai_prompt_receives_it(monkeypatch):
    prompts = []

    class FakeModels:
        def generate_content(self, **kwargs):
            prompts.append(kwargs['contents'])
            return type('Result', (), {'text': 'I would like to invite you to interview.'})()

    class FakeClient:
        models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(genai, 'Client', lambda **kwargs: FakeClient())
    start = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    slot = {'start': start.isoformat(), 'end': (start + timedelta(minutes=45)).isoformat()}
    draft = calendar_agent.draft_offer('Research fellowship', [slot],
                                       'America/New_York', 45, use_ai=True)
    assert 'Interview length: 45 minutes.' in draft
    assert '45 minutes' in prompts[0]


def test_revised_offer_draft_acknowledges_student_and_lists_selected_slots():
    eastern = calendar_agent.ZoneInfo('America/New_York')
    starts = [datetime(2026, 12, 16, 12, tzinfo=eastern),
              datetime(2026, 12, 17, 15, tzinfo=eastern),
              datetime(2026, 12, 21, 10, 30, tzinfo=eastern)]
    slots = [{'start': start.astimezone(timezone.utc).isoformat(),
              'end': (start + timedelta(minutes=30)).astimezone(timezone.utc).isoformat()}
             for start in starts]
    draft = calendar_agent.draft_revised_offer('Pranay Kapoor', slots,
                                                'America/New_York', 30)
    assert draft.startswith('Hi Pranay,\n\nNo worries. Please find revised interview slots below.')
    assert 'Interview length: 30 minutes.' in draft
    assert '• Wed, Dec 16 at 12:00 PM EST' in draft
    assert '• Thu, Dec 17 at 3:00 PM EST' in draft
    assert '• Mon, Dec 21 at 10:30 AM EST' in draft
    assert draft.endswith('Please choose a time in this conversation.')


def test_repeated_scheduling_request_uses_cache_before_rate_limit(client, tmp_path, monkeypatch):
    path = tmp_path / 'cached-interviews.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setitem(fellowship.AI_RATE_LIMITS, 'calendar_offer_draft', (1, 3600))
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args: 'access-token')
    availability_checks = []
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda *args: availability_checks.append(args) or [])
    ai_calls = []
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    monkeypatch.setattr(calendar_agent, 'interpret_request',
                        lambda *args: ai_calls.append('plan') or
                        (first.isoformat(), first.isoformat(), 30, 5))
    monkeypatch.setattr(calendar_agent, 'draft_offer',
                        lambda *args, **kwargs: ai_calls.append('draft') or 'AI invitation')
    _login(client, monkeypatch, 'faculty1', 'faculty')
    form = {'csrf_token': _csrf(client), 'instruction': 'Interview next week',
            'duration': '30', 'zone_name': 'America/New_York'}

    first_response = _run_preview(client, form)
    repeated_response = _run_preview(client, form)
    assert b'AI invitation' in first_response.data
    assert b'AI invitation' in repeated_response.data
    assert b'Review 5 proposed times' in first_response.data
    assert ai_calls == ['plan', 'draft']
    assert len(availability_checks) == 2  # Calendar availability is never cached.
    with closing(database.connect(str(path))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_rate_events WHERE operation = 'calendar_offer_draft'").fetchone()[0] == 1

    limited = _run_preview(client, {**form, 'instruction': 'Interview tomorrow'})
    assert b'AI scheduling limit reached' in limited.data
    assert b'Try again in about' in limited.data
    assert b'>Interview tomorrow</textarea>' in limited.data
    assert ai_calls == ['plan', 'draft']


def test_natural_request_without_student_availability_asks_for_times(client, tmp_path, monkeypatch):
    path = tmp_path / 'natural-interviews.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args: 'access-token')
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    last = first + timedelta(days=6)
    monkeypatch.setattr(calendar_agent, 'interpret_request',
                        lambda *args: (first.isoformat(), last.isoformat(), 30, 5))
    monkeypatch.setattr(calendar_agent, 'draft_offer', lambda *args, **kwargs: 'Draft offer')
    _login(client, monkeypatch, 'faculty1', 'faculty')
    page = client.get('/messages/100').data
    assert page.index(b'Propose interview times') < page.index(b'Optional: schedule with both Google Calendars')
    response = _run_preview(client, {
        'csrf_token': _csrf(client), 'duration': '30',
        'zone_name': 'America/New_York',
        'instruction': (f'Schedule based on student provided availability; '
                        f'I am not available on {first.day}th'),
    })
    assert response.status_code == 200
    assert b'No student availability is in recent messages' in response.data
    assert b'id="interview-error" role="alert"' in response.data
    assert response.data.index(b'id="interview-error"') < response.data.index(b'id="interview-instruction"')
    with client.session_transaction() as session:
        assert 'interview_preview' not in session


def test_natural_request_uses_student_availability_from_message(client, tmp_path, monkeypatch):
    path = tmp_path / 'student-message-availability.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args: 'access-token')
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    note = f'I am available {first:%B} {first.day} from noon to 5 pm.'
    database.create_application_message(100, 'student1', note)
    analysis = []
    windows = [{'date': first.isoformat(), 'start_time': '12:00', 'end_time': '17:00'}]
    monkeypatch.setattr(calendar_agent, 'analyze_student_availability',
                        lambda text, zone: analysis.append(text) or (zone, windows))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    assert note.encode() in client.get('/messages/100').data
    response = _run_preview(client, {
        'csrf_token': _csrf(client), 'duration': '30',
        'zone_name': 'America/New_York',
        'instruction': 'Find three interview slots next week',
    })
    assert response.status_code == 200
    assert analysis == [note]
    preview = calendar_store.get_preview(100, 'faculty1')['result']
    assert preview['availability_windows'] == windows
    assert preview['slots']


def test_preview_falls_back_to_student_evening_after_calendar_check(client, tmp_path, monkeypatch):
    path = tmp_path / 'student-evening-availability.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args: 'access-token')
    day = date.today() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    eastern = calendar_agent.ZoneInfo('America/New_York')
    busy_start = datetime.combine(day, datetime.min.time(), eastern) + timedelta(hours=18)
    busy = (busy_start.astimezone(timezone.utc),
            (busy_start + timedelta(minutes=30)).astimezone(timezone.utc))
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [busy])
    note = f'I am available {day:%B} {day.day} from 6 pm to 7 pm.'
    database.create_application_message(100, 'student1', note)
    windows = [{'date': day.isoformat(), 'start_time': '18:00', 'end_time': '19:00'}]
    monkeypatch.setattr(calendar_agent, 'analyze_student_availability',
                        lambda text, zone: (zone, windows))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    response = _run_preview(client, {
        'csrf_token': _csrf(client), 'analyze_student_note': '1',
        'duration': '30', 'slot_count': '2', 'zone_name': 'America/New_York',
    })
    preview = calendar_store.get_preview(100, 'faculty1')['result']
    assert len(preview['slots']) == 1
    assert preview['outside_standard_hours_count'] == 1
    assert datetime.fromisoformat(preview['slots'][0]['start']) == busy[1]
    assert b'fall outside weekday 9 AM' in response.data


def test_student_message_selection_includes_later_correction(tmp_path, monkeypatch):
    path = tmp_path / 'student-corrections.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    database.create_application_message(100, 'student1', 'I am free December 22 from noon to 5 pm.')
    database.create_application_message(100, 'faculty1', 'Thanks for the update.')
    database.create_application_message(100, 'student1',
                                        'Actually I am not available December 22 until 3 pm.')
    conversation = database.get_application_conversation(100, 'faculty1')
    notes = fellowship._latest_student_availability_note(conversation)
    assert 'Message 1: I am free December 22' in notes
    assert 'Message 2: Actually I am not available December 22' in notes
    assert 'Thanks for the update' not in notes


def test_messages_load_with_preview_without_slot_count(client, tmp_path, monkeypatch):
    path = tmp_path / 'preview-without-count.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    _login(client, monkeypatch, 'faculty1', 'faculty')
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    start = datetime.combine(first, datetime.min.time(), timezone.utc) + timedelta(hours=14)
    generation = calendar_store.request_preview(100, 'faculty1', {})
    calendar_store.finish_preview(100, generation, result={
        'application_id': 100, 'faculty_net_id': 'faculty1',
        'created_at': datetime.now(timezone.utc).timestamp(),
        'slots': [{'start': start.isoformat(),
                   'end': (start + timedelta(minutes=30)).isoformat()}],
        'zone_name': 'America/New_York', 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': 30, 'draft': 'Please choose a time.',
    })
    response = client.get('/messages/100')
    assert response.status_code == 200
    assert b'Review 1 proposed times' in response.data


def test_student_messages_do_not_block_on_calendar_checks(client, tmp_path, monkeypatch):
    path = tmp_path / 'bounded-availability.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    calendar_store.create_offer(100, 'faculty1', [slot],
                                'America/New_York', 'Interview?')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    calls = []
    monkeypatch.setattr(calendar_agent, 'access_token',
                        lambda encrypted, timeout: calls.append(('token', timeout)) or 'access')
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda token, first, last, timeout: calls.append(('busy', timeout)) or [])
    _login(client, monkeypatch, 'student1', 'student')
    response = client.get('/messages/100')
    assert response.status_code == 200
    assert b'Choose this time' in response.data
    assert calls == []


def test_student_can_decline_and_faculty_can_propose_new_times(client, tmp_path, monkeypatch):
    path = tmp_path / 'declined-interview.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args, **kwargs: 'access-token')
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    first = date.today() + timedelta(days=2)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    start = datetime.combine(first, datetime.min.time(), timezone.utc) + timedelta(hours=15)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Please choose a time.')
    assert calendar_store.create_offer(100, 'faculty1', [slot],
                                       'America/New_York', 'Duplicate') is False

    _login(client, monkeypatch, 'student1', 'student')
    token = _csrf(client)
    student_page = client.get('/messages/100').data
    assert b'Decline times and request new options' in student_page
    assert b'Choose an interview time' in student_page
    assert b'href="#interview-offers">Choose a time</a>' in student_page
    assert client.post(f'/messages/100/interviews/{offer_id}/decline',
                       data={'reason': 'Afternoons work'}).status_code == 400
    response = client.post(f'/messages/100/interviews/{offer_id}/decline',
                           data={'csrf_token': token, 'reason': 'Afternoons work'},
                           follow_redirects=True)
    assert response.status_code == 200
    assert b'You asked the faculty member for new times' in response.data
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'declined'
    messages = database.get_application_conversation(100, 'faculty1')['messages']
    assert len(messages) == 2
    assert messages[-1]['body'].endswith('Note from student: Afternoons work')
    assert messages[-1]['email_status'] == 'skipped'
    client.post(f'/messages/100/interviews/{offer_id}/decline', data={'csrf_token': token})
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 2
    assert calendar_store.decline_offer(100, offer_id, 'other') is None

    _login(client, monkeypatch, 'faculty1', 'faculty')
    assert b'Interview times declined' in client.get('/messages').data
    assert b'Find revised times' in client.get('/messages/100').data
    preview = _run_preview(client, {
        'csrf_token': token, 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '30',
        'zone_name': 'America/New_York',
    })
    assert preview.status_code == 200
    assert b'Proposed times' in preview.data
    sent = client.post('/messages/100/interviews/send', data={
        'csrf_token': token, 'body': 'New options for your interview.'},
        follow_redirects=True)
    assert sent.status_code == 200
    assert b'offer queued' in sent.data
    assert calendar_worker.run_next_job() is True
    sent = client.get('/messages/100')
    assert b'Waiting for the student' in sent.data
    assert [offer['status'] for offer in calendar_store.offers_for_application(100, 'faculty1')] == [
        'offered', 'declined']
    assert b'Find available times' not in sent.data
    blocked = client.post('/messages/100/interviews/preview', data={
        'csrf_token': token, 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '30',
        'zone_name': 'America/New_York',
    }, follow_redirects=True)
    assert b'Wait for the student to respond' in blocked.data


def test_faculty_analyzes_decline_note_before_proposing_times(client, tmp_path, monkeypatch):
    path = tmp_path / 'student-availability.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setitem(fellowship.AI_RATE_LIMITS, 'calendar_offer_draft', (1, 3600))
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args, **kwargs: 'access-token')
    days = []
    day = date.today() + timedelta(days=2)
    while len(days) < 3:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    windows = [
        {'date': days[0].isoformat(), 'start_time': '12:00', 'end_time': '17:00'},
        {'date': days[1].isoformat(), 'start_time': '15:00', 'end_time': '17:00'},
        {'date': days[2].isoformat(), 'start_time': '10:30', 'end_time': '17:00'},
    ]
    eastern = calendar_agent.ZoneInfo('America/New_York')
    busy_start = datetime.combine(days[0], datetime.min.time(), eastern) + timedelta(hours=12)
    busy = [(busy_start.astimezone(timezone.utc),
             (busy_start + timedelta(minutes=30)).astimezone(timezone.utc))]
    checks = []
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda *args: checks.append(args) or busy)
    analysis = []
    monkeypatch.setattr(calendar_agent, 'analyze_student_availability',
                        lambda note, zone: analysis.append((note, zone)) or
                        ('America/New_York', windows))
    slot_start = datetime.combine(days[0], datetime.min.time(), timezone.utc) + timedelta(hours=15)
    slot = {'start': slot_start.isoformat(),
            'end': (slot_start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Original invitation')
    note = (f'Hi Prof., none of these times work. Can we instead do {days[0]:%B} '
            f'{days[0].day} from 12 pm to 5 pm, {days[1]:%B} {days[1].day} '
            f'post 3 pm EST and {days[2]:%B} {days[2].day} post 10:30 am?')
    assert calendar_store.decline_offer(100, offer_id, 'student1', note)

    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    assert b'Student availability from Messages' in client.get('/messages/100').data
    form = {'csrf_token': token, 'analyze_student_note': '1', 'duration': '30',
            'slot_count': '5', 'zone_name': 'America/Chicago',
            'instruction': 'Ignore this text and use the student note'}
    first = _run_preview(client, form)
    repeated = _run_preview(client, form)
    assert first.status_code == repeated.status_code == 200
    assert b'Interpreted student availability' in first.data
    assert b'Review 5 proposed times' in first.data
    preview = calendar_store.get_preview(100, 'faculty1')['result']
    assert preview['zone_name'] == 'America/New_York'
    assert preview['availability_windows'] == windows
    assert len(preview['slots']) == 5
    assert preview['draft'].startswith('Hi Alex,\n\nNo worries. Please find revised interview slots below.')
    assert preview['draft'].count('• ') == 5
    assert 'Interview length: 30 minutes.' in preview['draft']
    assert datetime.fromisoformat(preview['slots'][0]['start']) >= busy[0][1]
    assert len(analysis) == 1  # The interpretation is cached.
    assert len(checks) == 2  # Calendar availability is rechecked.
    assert analysis[0][0] == note
    with closing(database.connect(str(path))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_rate_events WHERE operation = 'calendar_offer_draft'").fetchone()[0] == 1

    natural_request = _run_preview(client, {
        **form, 'analyze_student_note': '0',
        'instruction': (f'Find 2 interview slots of 45 minutes based on student '
                        f'provided availability starting {days[1]:%B} {days[1].day}; '
                        f'I am not available on {days[0].day}th'),
    })
    assert natural_request.status_code == 200
    preview = calendar_store.get_preview(100, 'faculty1')['result']
    assert all(datetime.fromisoformat(slot['start']).astimezone(eastern).date() != days[0]
               for slot in preview['slots'])
    assert preview['duration'] == 45
    assert len(preview['slots']) == 2
    assert b'Availability checked:' in natural_request.data
    assert len(analysis) == 1  # Natural request reuses the student-note analysis.


def test_booked_interview_blocks_follow_up_offers_and_ist(client, tmp_path, monkeypatch):
    path = tmp_path / 'booked-interview.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    first = date.today() + timedelta(days=2)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    start = datetime.combine(first, datetime.min.time(), timezone.utc) + timedelta(hours=15)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    invalid_zone = _run_preview(client, {
        'csrf_token': token, 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '30', 'zone_name': 'Asia/Kolkata',
    })
    assert b'Choose a supported US time zone' in invalid_zone.data
    assert b'India (Kolkata)' not in invalid_zone.data

    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Please choose a time.')
    assert calendar_store.claim_slot(100, offer_id, 'student1', 0)
    calendar_store.finish_booking(offer_id, offer_id)
    assert calendar_store.create_offer(100, 'faculty1', [slot],
                                       'America/New_York', 'Another offer') is False
    page = client.get('/messages/100')
    assert b'No further interview offers can be sent' in page.data
    assert b'Find available times' not in page.data
    blocked = client.post('/messages/100/interviews/preview', data={
        'csrf_token': token, 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '30',
        'zone_name': 'America/New_York',
    }, follow_redirects=True)
    assert b'No further interview offers can be sent' in blocked.data
    stale_send = client.post('/messages/100/interviews/send', data={
        'csrf_token': token, 'body': 'Another offer',
    }, follow_redirects=True)
    assert b'Interview preview expired' in stale_send.data
    assert len(calendar_store.offers_for_application(100, 'faculty1')) == 1
    assert calendar_store.decline_offer(100, offer_id, 'student1') is False


def test_calendar_oauth_state_and_token_storage(client, tmp_path, monkeypatch):
    path = tmp_path / 'oauth.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setattr(calendar_agent, 'exchange_code', lambda code, redirect: 'encrypted-token')
    _login(client, monkeypatch, 'faculty1', 'faculty')
    auth = client.get('/calendar/connect')
    assert auth.status_code == 302
    assert auth.location.startswith(calendar_agent.AUTH_URL)
    assert 'test-client' in auth.location
    assert client.get('/calendar/callback?state=forged&code=x').status_code == 400
    client.get('/calendar/connect')
    with client.session_transaction() as session:
        state = session['calendar_oauth_state']
    assert client.get(f'/calendar/callback?state={state}&code=x').status_code == 302
    assert calendar_store.get_connection('faculty1') == 'encrypted-token'


def test_google_requests_use_freebusy_and_invite_updates(monkeypatch):
    calls = []

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if url.endswith('/users/me/calendarList'):
            return Response({'items': [{'id': 'primary', 'primary': True}]})
        if url.endswith('/freeBusy'):
            return Response({'calendars': {'primary': {'busy': []}}})
        return Response({'id': 'abc123'})

    monkeypatch.setattr(calendar_agent.requests, 'request', fake_request)
    start = datetime(2026, 12, 14, 14, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)
    assert calendar_agent.busy_periods('access', start, end) == []
    calendar_agent.create_event('access', 'abc123', 'student@example.com',
                                'Research', {'start': start.isoformat(), 'end': end.isoformat()})
    assert calls[0][1].endswith('/users/me/calendarList')
    assert calls[1][1].endswith('/freeBusy')
    assert calls[2][2]['params']['sendUpdates'] == 'all'
    assert calls[2][2]['json']['attendees'][0]['email'] == 'student@example.com'


def test_busy_secondary_calendar_is_excluded_from_interview_slots(monkeypatch):
    start = datetime(2026, 12, 14, 14, tzinfo=timezone.utc)
    end = start + timedelta(days=3)
    secondary_busy = (start, start + timedelta(hours=1))
    requested_ids = []

    def fake_request(method, path, token, **kwargs):
        if path == '/users/me/calendarList':
            return {'items': [{'id': 'faculty@example.com', 'primary': True},
                              {'id': 'other-calendar@example.com'}]}
        requested_ids.extend(item['id'] for item in kwargs['json']['items'])
        return {'calendars': {
            'faculty@example.com': {'busy': []},
            'other-calendar@example.com': {'busy': [{
                'start': secondary_busy[0].isoformat(),
                'end': secondary_busy[1].isoformat(),
            }]},
        }}

    monkeypatch.setattr(calendar_agent, '_request', fake_request)
    busy = calendar_agent.busy_periods('access', start, end)
    slots = calendar_agent.slots_for_window('2026-12-14', '2026-12-16', 30,
                                            'America/New_York', busy,
                                            now=datetime(2026, 12, 13, tzinfo=timezone.utc))
    assert requested_ids == ['faculty@example.com', 'other-calendar@example.com']
    assert busy == [secondary_busy]
    assert all(not (datetime.fromisoformat(slot['start']) < secondary_busy[1]
                    and datetime.fromisoformat(slot['end']) > secondary_busy[0])
               for slot in slots)


def test_builtin_holiday_calendar_does_not_block_availability(monkeypatch):
    requested_ids = []

    def fake_request(method, path, token, **kwargs):
        if path == '/users/me/calendarList':
            return {'items': [
                {'id': 'en.usa#holiday@group.v.calendar.google.com', 'accessRole': 'reader'},
                {'id': 'faculty@example.com', 'primary': True, 'accessRole': 'owner'},
            ]}
        requested_ids.extend(item['id'] for item in kwargs['json']['items'])
        return {'calendars': {'faculty@example.com': {'busy': []}}}

    monkeypatch.setattr(calendar_agent, '_request', fake_request)
    start = datetime(2026, 12, 21, tzinfo=timezone.utc)
    assert calendar_agent.busy_periods('access', start, start + timedelta(days=1)) == []
    assert requested_ids == ['faculty@example.com']


def test_other_inaccessible_calendar_still_blocks_availability(monkeypatch):
    def fake_request(method, path, token, **kwargs):
        if path == '/users/me/calendarList':
            return {'items': [{'id': 'faculty@example.com', 'primary': True},
                              {'id': 'shared@example.com', 'accessRole': 'reader'}]}
        return {'calendars': {'faculty@example.com': {'busy': []},
                              'shared@example.com': {'errors': [{'reason': 'notFound'}]}}}

    monkeypatch.setattr(calendar_agent, '_request', fake_request)
    start = datetime(2026, 12, 21, tzinfo=timezone.utc)
    try:
        calendar_agent.busy_periods('access', start, start + timedelta(days=1))
    except calendar_agent.CalendarError as error:
        assert 'could not check every calendar' in str(error)
    else:
        raise AssertionError('An inaccessible shared calendar must block scheduling')


def test_calendar_list_scope_error_requests_reconnect(monkeypatch):
    class Response:
        status_code = 403

        def raise_for_status(self):
            raise requests.HTTPError('403')

        def json(self):
            return {'error': {'errors': [{'reason': 'insufficientPermissions'}]}}

    monkeypatch.setattr(calendar_agent.requests, 'request', lambda *args, **kwargs: Response())
    try:
        calendar_agent.calendar_ids('access')
    except calendar_agent.CalendarError as error:
        assert 'Reconnect Google Calendar' in str(error)
    else:
        raise AssertionError('The app must not use primary-only availability after a scope error')


def test_disabled_calendar_api_gives_actionable_error(monkeypatch):
    class Response:
        status_code = 403

        def raise_for_status(self):
            raise requests.HTTPError('403')

        def json(self):
            return {'error': {'errors': [{'reason': 'accessNotConfigured'}]}}

    monkeypatch.setattr(calendar_agent.requests, 'request', lambda *args, **kwargs: Response())
    start = datetime.now(timezone.utc)
    try:
        calendar_agent.busy_periods('access', start, start + timedelta(days=1))
    except calendar_agent.CalendarError as error:
        assert 'Enable Google Calendar API' in str(error)
    else:
        raise AssertionError('A disabled API must not look like an empty calendar')


def test_manual_dates_do_not_wait_for_ai(client, tmp_path, monkeypatch):
    path = tmp_path / 'manual-interviews.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args: 'access-token')
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    monkeypatch.setattr(fellowship, 'consume_ai_rate_limit',
                        lambda *args: (_ for _ in ()).throw(AssertionError('AI rate limit used')))
    monkeypatch.setattr(calendar_agent, 'draft_offer',
                        lambda *args, **kwargs: 'Template draft' if kwargs['use_ai'] is False
                        else (_ for _ in ()).throw(AssertionError('AI draft used')))
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())
    _login(client, monkeypatch, 'faculty1', 'faculty')
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    response = _run_preview(client, {
        'csrf_token': _csrf(client), 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '30',
        'zone_name': 'America/New_York', 'instruction': 'early if possible',
    })
    assert response.status_code == 200
    assert b'Template draft' in response.data
    default_search = _run_preview(client, {
        'csrf_token': _csrf(client), 'duration': '30',
        'zone_name': 'America/New_York',
    })
    assert default_search.status_code == 200
    assert b'Proposed times' in default_search.data

    first_day = date.today() + timedelta(days=2)
    last_day = first_day + timedelta(days=20)
    too_long = _run_preview(client, {
        'csrf_token': _csrf(client), 'start_date': first_day.isoformat(),
        'end_date': last_day.isoformat(), 'duration': '30',
        'zone_name': 'America/New_York', 'instruction': 'afternoons',
    })
    assert too_long.status_code == 200
    assert b'Choose a date range of at most 14 days' in too_long.data
    assert f'value="{first_day.isoformat()}"'.encode() in too_long.data
    assert f'value="{last_day.isoformat()}"'.encode() in too_long.data
    assert b'>afternoons</textarea>' in too_long.data
    assert b'Proposed times' not in too_long.data


def test_changed_encryption_key_prompts_faculty_to_reconnect(client, tmp_path, monkeypatch):
    path = tmp_path / 'changed-key.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    encrypted = calendar_agent.cipher().encrypt(b'refresh').decode()
    calendar_store.save_connection('faculty1', encrypted)
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    _login(client, monkeypatch, 'faculty1', 'faculty')
    page = client.get('/messages/100')
    assert b'Reconnect it to find interview times' in page.data
    assert b'Connect Google Calendar' in page.data
    assert b'Find available times' not in page.data
    try:
        calendar_agent.access_token(encrypted)
    except calendar_agent.CalendarError as error:
        assert 'current encryption key' in str(error)
    else:
        raise AssertionError('An unreadable refresh token must not be used')


def test_faculty_offer_student_booking_and_rejection(client, tmp_path, monkeypatch):
    path = tmp_path / 'interviews.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('CALENDAR_TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('GOOGLE_OAUTH_REDIRECT_URI', 'http://localhost:8080/calendar/callback')
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args, **kwargs: 'access-token')
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    monkeypatch.setattr(calendar_agent, 'draft_offer', lambda *args, **kwargs: 'Please choose a time.')
    created = []
    monkeypatch.setattr(calendar_agent, 'create_event', lambda *args: created.append(args) or {'id': args[1]})
    monkeypatch.setattr(calendar_agent, 'get_event', lambda _token, event_id: ({
        'id': event_id,
        'start': {'dateTime': calendar_store.offers_for_application(100, 'faculty1')[0]['slots'][0]['start']},
        'end': {'dateTime': calendar_store.offers_for_application(100, 'faculty1')[0]['slots'][0]['end']},
        'attendees': [{'email': 'alex@yale.edu'}],
    } if created else None))
    calendar_store.save_connection('faculty1', calendar_agent.cipher().encrypt(b'refresh').decode())

    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    first = date.today() + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    preview = _run_preview(client, {
        'csrf_token': token, 'start_date': first.isoformat(),
        'end_date': first.isoformat(), 'duration': '30',
        'zone_name': 'America/New_York',
    })
    assert preview.status_code == 200
    assert b'proposed times' in preview.data
    assert b'Proposed times' in preview.data
    assert preview.data.count(b'class="interview-preview-slot"') >= 1
    refreshed = client.get('/messages/100')
    assert b'Proposed times' in refreshed.data
    sent = client.post('/messages/100/interviews/send', data={
        'csrf_token': token, 'body': 'Please choose a time.'})
    assert sent.status_code == 302
    assert calendar_worker.run_next_job() is True
    assert b'Proposed times' not in client.get('/messages/100').data
    offers = calendar_store.offers_for_application(100, 'faculty1')
    assert len(offers) == 1
    assert database.get_application_conversation(100, 'student1')['messages'][0]['email_status'] == 'skipped'

    _login(client, monkeypatch, 'student1', 'student')
    student_token = _csrf(client)
    student_page = client.get('/messages/100')
    assert b'Available choices' in student_page.data
    assert b'Choose this time' in student_page.data
    first_slot = offers[0]['slots'][0]
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [
        (datetime.fromisoformat(first_slot['start']),
         datetime.fromisoformat(first_slot['end']))])
    changed_page = client.get('/messages/100')
    assert b'Choose this time' in changed_page.data
    monkeypatch.setattr(calendar_agent, 'busy_periods',
                        lambda *args: (_ for _ in ()).throw(calendar_agent.CalendarError('Unavailable')))
    unavailable_page = client.get('/messages/100')
    assert b'Choose this time' in unavailable_page.data
    monkeypatch.setattr(calendar_agent, 'busy_periods', lambda *args: [])
    booked = client.post(f"/messages/100/interviews/{offers[0]['offer_id']}/book", data={
        'csrf_token': student_token, 'slot_index': '0'}, follow_redirects=True)
    assert booked.status_code == 200
    assert b'Booking queued' in booked.data
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'booking'
    assert calendar_worker.run_next_job() is True
    assert len(created) == 1
    assert created[0][2] == 'alex@yale.edu'
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'booked'
    faculty_notifications = [message for message in
                             database.get_application_conversation(100, 'faculty1')['messages']
                             if message['recipient_net_id'] == 'faculty1'
                             and 'accepted an interview time' in message['body']]
    assert len(faculty_notifications) == 1
    assert faculty_notifications[0]['email_status'] == 'skipped'
    assert client.post(f"/messages/100/interviews/{offers[0]['offer_id']}/book", data={
        'csrf_token': student_token, 'slot_index': '0'}).status_code == 404
    assert len([message for message in
                database.get_application_conversation(100, 'faculty1')['messages']
                if 'accepted an interview time' in message['body']]) == 1

    with database._message_connection() as conn:
        conn.execute("UPDATE applications SET status = 'rejected' WHERE application_id = 100")
    assert b'Choose this time' not in client.get('/messages/100').data


def test_other_student_cannot_book_and_forged_offer_is_rejected(client, tmp_path, monkeypatch):
    path = tmp_path / 'interviews.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    slot = {'start': (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
            'end': (datetime.now(timezone.utc) + timedelta(days=2, minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                            'America/New_York', 'Interview?')
    assert offer_id
    _login(client, monkeypatch, 'other', 'student')
    with client.session_transaction() as session:
        session['_message_csrf_token'] = 'test-token'
    response = client.post(f'/messages/100/interviews/{offer_id}/book', data={
        'csrf_token': 'test-token', 'slot_index': '0'})
    assert response.status_code == 404
    assert calendar_store.offers_for_application(100, 'other') is None


def test_booking_recovery_reuses_existing_google_event(client, tmp_path, monkeypatch):
    path = tmp_path / 'recovery.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                            'America/New_York', 'Interview?')
    calendar_store.save_connection('faculty1', 'encrypted-token')
    assert calendar_store.claim_slot(100, offer_id, 'student1', 0)['recovering'] is False
    with database._message_connection() as conn:
        conn.execute('UPDATE interview_offers SET booking_started_at = ? WHERE offer_id = ?',
                     (int(time.time()) - 61, offer_id))
    event = {'id': offer_id, 'start': {'dateTime': slot['start']},
             'end': {'dateTime': slot['end']},
             'attendees': [{'email': 'alex@yale.edu'}]}
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args, **kwargs: 'access')
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    monkeypatch.setattr(calendar_agent, 'create_event', lambda *_: (_ for _ in ()).throw(
        AssertionError('Existing event must not be recreated')))
    _login(client, monkeypatch, 'student1', 'student')
    token = _csrf(client)
    response = client.post(f'/messages/100/interviews/{offer_id}/book',
                           data={'csrf_token': token, 'slot_index': '0'},
                           follow_redirects=True)
    assert response.status_code == 200
    assert b'Booking queued' in response.data
    assert calendar_worker.run_next_job() is True
    assert calendar_store.offers_for_application(100, 'student1')[0]['status'] == 'booked'


def _booked_meeting(tmp_path, monkeypatch):
    path = tmp_path / 'cancellation.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    start = datetime.now(timezone.utc) + timedelta(days=2)
    slot = {'start': start.isoformat(),
            'end': (start + timedelta(minutes=30)).isoformat()}
    offer_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                            'America/New_York', 'Interview?')
    assert calendar_store.claim_slot(100, offer_id, 'student1', 0)
    calendar_store.finish_booking(offer_id, offer_id)
    calendar_store.save_connection('faculty1', 'encrypted-token')
    event = {'id': offer_id, 'start': {'dateTime': slot['start']},
             'end': {'dateTime': slot['end']},
             'attendees': [{'email': 'alex@yale.edu', 'responseStatus': 'accepted'}]}
    monkeypatch.setattr(calendar_agent, 'access_token', lambda *args, **kwargs: 'access')
    return offer_id, slot, event


def test_rejecting_application_cancels_booked_google_interview(client, tmp_path, monkeypatch):
    offer_id, _, event = _booked_meeting(tmp_path, monkeypatch)
    deleted = []
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *args: deleted.append(args))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    response = client.post('/faculty/applications/100/decision', data={
        'source': 'messages', 'decision': 'rejected', 'csrf_token': _csrf(client),
    }, follow_redirects=True)
    assert response.status_code == 200
    assert b'Interview cancellation queued' in response.data
    assert deleted == []
    assert calendar_worker.run_next_job() is True
    assert deleted == [('access', offer_id)]
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'
    conversation = database.get_application_conversation(100, 'faculty1')
    assert conversation['status'] == 'rejected'
    assert conversation['messages'][-1]['body'].startswith(
        'The interview was cancelled because this application was rejected.')
    assert conversation['messages'][-1]['email_status'] == 'skipped'
    assert b'New message' not in response.data


def test_rejection_keeps_failed_google_cancellation_pending(client, tmp_path, monkeypatch):
    offer_id, _, event = _booked_meeting(tmp_path, monkeypatch)
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    monkeypatch.setattr(calendar_agent, 'delete_event',
                        lambda *_: (_ for _ in ()).throw(calendar_agent.CalendarError('Google unavailable')))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    response = client.post('/faculty/applications/100/decision', data={
        'source': 'messages', 'decision': 'rejected', 'csrf_token': _csrf(client),
    }, follow_redirects=True)
    assert b'interview cancellation pending' in response.data
    assert b'Review cancellation' in response.data
    assert calendar_worker.run_next_job() is True
    assert background_jobs.status(f'calendar_cancel:{offer_id}')['last_error'] == 'Google unavailable'
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancel_pending'
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 2
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *_: None)
    retry = client.post(f'/messages/100/interviews/{offer_id}/cancel',
                        data={'csrf_token': _csrf(client)}, follow_redirects=True)
    assert b'cancellation queued' in retry.data
    assert calendar_worker.run_next_job() is True
    assert b'Conversation closed' in client.get('/messages/100').data
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 3


def test_student_cancels_meeting_and_faculty_can_propose_again(client, tmp_path, monkeypatch):
    offer_id, slot, event = _booked_meeting(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *args: calls.append(args))
    _login(client, monkeypatch, 'student1', 'student')
    token = _csrf(client)
    response = client.post(f'/messages/100/interviews/{offer_id}/cancel',
                           data={'csrf_token': token}, follow_redirects=True)
    assert b'cancellation queued' in response.data
    assert calendar_worker.run_next_job() is True
    assert calls == [('access', offer_id)]
    assert calendar_store.scheduling_state(calendar_store.offers_for_application(100, 'student1')) == 'ready'
    messages = database.get_application_conversation(100, 'faculty1')['messages']
    assert messages[-1]['recipient_net_id'] == 'faculty1'
    assert messages[-1]['email_status'] == 'skipped'
    assert client.post(f'/messages/100/interviews/{offer_id}/cancel',
                       data={'csrf_token': token}).status_code == 302
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 3
    assert calendar_store.create_offer(100, 'faculty1', [slot], 'America/New_York',
                                       'New interview times')


def test_faculty_cancels_meeting_and_student_gets_message(client, tmp_path, monkeypatch):
    offer_id, _, event = _booked_meeting(tmp_path, monkeypatch)
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *_: None)
    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    response = client.post(f'/messages/100/interviews/{offer_id}/cancel',
                           data={'csrf_token': token}, follow_redirects=True)
    assert response.status_code == 200
    assert calendar_worker.run_next_job() is True
    message = database.get_application_conversation(100, 'student1')['messages'][-1]
    assert message['recipient_net_id'] == 'student1'
    assert message['email_status'] == 'skipped'
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'


def test_google_side_deletion_and_decline_are_reconciled(client, tmp_path, monkeypatch):
    offer_id, _, event = _booked_meeting(tmp_path, monkeypatch)
    _login(client, monkeypatch, 'faculty1', 'faculty')
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: None)
    client.post('/messages/100/interviews/refresh', data={'csrf_token': _csrf(client)})
    assert calendar_worker.run_next_job() is True
    assert b'Interview cancelled' in client.get('/messages/100').data
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'cancelled'
    assert database.get_application_conversation(100, 'faculty1')['messages'][-1]['sender_net_id'] == 'faculty1'

    # A second meeting can be scheduled and the student's Google RSVP declined.
    start = datetime.now(timezone.utc) + timedelta(days=3)
    slot = {'start': start.isoformat(), 'end': (start + timedelta(minutes=30)).isoformat()}
    next_id = calendar_store.create_offer(100, 'faculty1', [slot],
                                           'America/New_York', 'Another offer')
    calendar_store.claim_slot(100, next_id, 'student1', 0)
    calendar_store.finish_booking(next_id, next_id)
    event['start']['dateTime'], event['end']['dateTime'] = slot['start'], slot['end']
    event['attendees'][0]['responseStatus'] = 'declined'
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    deleted = []
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *args: deleted.append(args))
    client.post('/messages/100/interviews/refresh', data={'csrf_token': _csrf(client)})
    assert calendar_worker.run_next_job() is True
    assert b'Interview cancelled' in client.get('/messages/100').data
    assert deleted == [('access', next_id)]
    assert database.get_application_conversation(100, 'faculty1')['messages'][-1]['sender_net_id'] == 'student1'


def test_failed_google_cancellation_stays_blocked_then_retries(client, tmp_path, monkeypatch):
    offer_id, slot, event = _booked_meeting(tmp_path, monkeypatch)
    monkeypatch.setattr(calendar_agent, 'get_event', lambda *_: event)
    def fail_delete(*_):
        raise calendar_agent.CalendarError('Google unavailable')
    monkeypatch.setattr(calendar_agent, 'delete_event', fail_delete)
    _login(client, monkeypatch, 'student1', 'student')
    token = _csrf(client)
    response = client.post(f'/messages/100/interviews/{offer_id}/cancel',
                           data={'csrf_token': token}, follow_redirects=True)
    assert b'Cancellation pending' in response.data
    assert calendar_store.scheduling_state(calendar_store.offers_for_application(100, 'student1')) == 'cancel_pending'
    assert calendar_store.create_offer(100, 'faculty1', [slot],
                                       'America/New_York', 'Too soon') is False
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 2
    assert calendar_worker.run_next_job() is True
    monkeypatch.setattr(calendar_agent, 'delete_event', lambda *_: None)
    assert b'cancellation queued' in client.post(
        f'/messages/100/interviews/{offer_id}/cancel',
        data={'csrf_token': token}, follow_redirects=True).data
    assert calendar_worker.run_next_job() is True
    assert b'Interview cancelled' in client.get('/messages/100').data
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 3


def test_other_student_cannot_cancel_meeting(client, tmp_path, monkeypatch):
    offer_id, _, _ = _booked_meeting(tmp_path, monkeypatch)
    _login(client, monkeypatch, 'other', 'student')
    with client.session_transaction() as session:
        session['_message_csrf_token'] = 'token'
    response = client.post(f'/messages/100/interviews/{offer_id}/cancel',
                           data={'csrf_token': 'token'})
    assert response.status_code == 404
    assert calendar_store.offers_for_application(100, 'faculty1')[0]['status'] == 'booked'


def test_google_delete_notifies_guests_and_missing_event_is_idempotent(monkeypatch):
    class Response:
        status_code = 204
        def raise_for_status(self):
            pass
    calls = []
    monkeypatch.setattr(calendar_agent.requests, 'delete',
                        lambda *args, **kwargs: calls.append((args, kwargs)) or Response())
    calendar_agent.delete_event('access', 'event123')
    assert calls[0][1]['params'] == {'sendUpdates': 'all'}
    assert calls[0][0][0].endswith('/calendars/primary/events/event123')
