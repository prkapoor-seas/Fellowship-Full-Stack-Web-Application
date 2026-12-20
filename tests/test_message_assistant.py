import pytest

import calendar_store
import database
import message_assistant
from tests.test_application_messages import _create_database, _csrf, _login

URL = '/messages/100/assistant/suggest'


@pytest.fixture
def thread(tmp_path, monkeypatch):
    path = tmp_path / 'thread.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    monkeypatch.setenv('GEMINI_API_KEY', 'test')
    database.create_application_message(100, 'student1', 'I am free Wednesday.')


@pytest.mark.parametrize(('actor', 'role'), [('student1', 'student'), ('faculty1', 'faculty')])
def test_private_revision_and_scheduling(client, monkeypatch, thread, actor, role):
    calls = []

    def suggest(context):
        calls.append(context)
        return {'draft': 'Would a 45-minute interview work?', 'open_scheduler': True,
                'duration_minutes': 45}

    monkeypatch.setattr(message_assistant, 'suggest_reply', suggest)
    _login(client, monkeypatch, actor, role)
    form = {'csrf_token': _csrf(client), 'instruction': 'Arrange a 45-minute interview',
            'draft': 'Could we meet?'}
    first = client.post(URL, data=form)
    assert first.status_code == 200
    assert first.json['duration_minutes'] == 45
    assert first.json['scheduling_target'] == (
        'guided-scheduling' if role == 'student' else 'schedule-interview')
    assert client.post(URL, data=form).json == first.json
    assert len(calls) == 1
    assert calls[0]['role'] == role
    assert calls[0]['recipient_role'] == ('faculty' if role == 'student' else 'student')
    assert calls[0]['user_name'] == ('Alex Student' if role == 'student' else 'Casey Faculty')
    assert calls[0]['recipient_name'] == ('Casey Faculty' if role == 'student' else 'Alex Student')
    assert calls[0]['thread'][-1]['text'] == 'I am free Wednesday.'
    form.update(instruction='Make it warmer', draft=first.json['draft'])
    assert client.post(URL, data=form).status_code == 200
    assert calls[-1]['current_draft'] == first.json['draft']
    assert len(database.get_application_conversation(100, actor)['messages']) == 1
    assert not calendar_store.offers_for_application(100, actor)


def test_drafting_requires_participation_open_thread_and_csrf(client, thread, monkeypatch):
    _login(client, monkeypatch, 'faculty1', 'faculty')
    form = {'instruction': 'Please draft a reply'}
    assert client.post(URL, data=form).status_code == 400
    form['csrf_token'] = _csrf(client)
    _login(client, monkeypatch, 'other', 'student')
    assert client.post(URL, data=form).status_code == 404
    _login(client, monkeypatch, 'student1', 'student')
    with database._message_connection() as conn:
        conn.execute("UPDATE applications SET status='rejected' WHERE application_id=100")
    assert client.post(URL, data=form).status_code == 409
    assert b'Draft or revise with AI' not in client.get('/messages/100').data
