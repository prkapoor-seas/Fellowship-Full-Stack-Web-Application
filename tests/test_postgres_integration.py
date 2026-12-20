"""Exercise the real data paths against disposable PostgreSQL test databases."""

import os
from pathlib import Path

import psycopg
import pytest
from werkzeug.security import generate_password_hash

from analytics import store
import database
import calendar_store


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def postgres_databases(monkeypatch):
    web_url = os.getenv('POSTGRES_TEST_URL')
    analytics_url = os.getenv('POSTGRES_TEST_ANALYTICS_URL')
    if not web_url or not analytics_url:
        pytest.skip('Set POSTGRES_TEST_URL and POSTGRES_TEST_ANALYTICS_URL')
    if not web_url.split('?', 1)[0].endswith('/labsatyale_test'):
        raise RuntimeError('Refusing to use a non-test web database')
    if not analytics_url.split('?', 1)[0].endswith('/labsatyale_analytics_test'):
        raise RuntimeError('Refusing to use a non-test analytics database')

    for url, schema in ((web_url, 'web.sql'), (analytics_url, 'analytics.sql')):
        with psycopg.connect(url) as conn:
            conn.execute((ROOT / 'postgres' / 'schemas' / schema).read_text())
            if schema == 'web.sql':
                conn.execute((ROOT / 'postgres' / 'migrations' /
                              '003_calendar_interviews.sql').read_text())
                conn.execute((ROOT / 'postgres' / 'migrations' /
                              '004_interview_declines.sql').read_text())
                conn.execute((ROOT / 'postgres' / 'migrations' /
                              '005_interview_cancellation.sql').read_text())
                conn.execute((ROOT / 'postgres' / 'migrations' /
                              '006_shared_calendar_assistant.sql').read_text())
            tables = conn.execute('''SELECT tablename FROM pg_tables
                                     WHERE schemaname = 'public' ''').fetchall()
            for (table,) in tables:
                conn.execute(f'TRUNCATE TABLE "{table}" RESTART IDENTITY CASCADE')

    monkeypatch.setenv('DATABASE_URL', web_url)
    monkeypatch.setenv('ANALYTICS_DATABASE_URL', analytics_url)
    store._initialized = False
    yield
    store._initialized = False


def test_web_and_analytics_postgres_roundtrip(postgres_databases, client):
    web_url = os.environ['POSTGRES_TEST_URL']
    with psycopg.connect(web_url) as conn:
        conn.execute('''INSERT INTO users VALUES
            ('student-test','Test','Student','student-test@example.org',%s,'student'),
            ('faculty-test','Test','Faculty','faculty-test@example.org',%s,'faculty')''',
            (generate_password_hash('test-password'), generate_password_hash('test-password')))
        conn.execute("INSERT INTO students(net_id, academic_standing) VALUES ('student-test','Senior')")
        conn.execute("INSERT INTO faculty(net_id) VALUES ('faculty-test')")
        conn.execute("INSERT INTO labs(lab_name, faculty_net_id) VALUES ('Test Lab','faculty-test')")
        conn.execute('''INSERT INTO fellowships(lab_num,name,minimum_standing_rank)
                        VALUES (1,'Test Fellowship',3)''')
        conn.execute('''INSERT INTO applications(fellowship_id,student_net_id)
                        VALUES (1,'student-test')''')

    assert len(database.get_fellowship_information()) == 1
    assert database.get_eligible_fellowship_ids('student-test') == [1]
    assert client.get('/fellowships').status_code == 200

    response = client.post('/login', data={
        'net_id': 'student-test', 'password': 'test-password',
    })
    assert response.status_code == 302
    assert client.get('/applications').status_code == 200
    assert client.get('/messages').status_code == 200

    message_id = database.create_application_message(1, 'student-test', 'Test message')
    assert message_id == 1
    assert database.get_application_conversation(1, 'student-test')['messages'][0]['body'] == 'Test message'
    assert database.get_application_conversation(1, 'other-user') is None
    faculty_message = database.create_application_message(1, 'faculty-test', 'Interview?')
    assert faculty_message
    assert database.claim_next_message_email() is None
    calendar_store.save_connection('faculty-test', 'encrypted-test-token')
    assert calendar_store.get_connection('faculty-test') == 'encrypted-test-token'
    slots = [{'start': '2030-01-02T14:00:00+00:00',
              'end': '2030-01-02T14:30:00+00:00'}]
    offer_id = calendar_store.create_offer(1, 'faculty-test', slots,
                                           'America/New_York', 'Please interview')
    assert calendar_store.offers_for_application(1, 'student-test')[0]['offer_id'] == offer_id
    offer_message = database.get_application_conversation(1, 'student-test')['messages'][-1]
    assert offer_message['body'] == 'Please interview'
    assert offer_message['email_status'] == 'skipped'
    assert database.claim_next_message_email() is None
    claim = calendar_store.claim_slot(1, offer_id, 'student-test', 0)
    assert claim['student_email'] == 'student-test@example.org'
    calendar_store.finish_booking(offer_id, offer_id)
    assert calendar_store.offers_for_application(1, 'faculty-test')[0]['status'] == 'booked'
    assert calendar_store.claim_slot(1, offer_id, 'student-test', 0) is None
    assert database.save_fellowship('student-test', 1)
    assert len(database.get_saved_fellowships('student-test')) == 1
    assert database.update_application_status(1, 'faculty-test', 'rejected')
    assert database.create_application_message(1, 'student-test', 'Too late') is False

    assert database.consume_ai_rate_limit('student-test', 'insights', 1, 60)[0]
    assert not database.consume_ai_rate_limit('student-test', 'insights', 1, 60)[0]

    store.write_ab_log({'event': 'variation_presented', 'test': 'pg-test', 'variant': 'A'})
    assert store.summarize('pg-test')[0]['impressions'] == 1
    store.register_genai_approaches([
        {'id': 'one', 'name': 'One', 'prompt_version': 'v1'},
        {'id': 'two', 'name': 'Two', 'prompt_version': 'v1'},
    ])
    assert store.record_genai_preference('comparison-1', 'one', 'two', 'one')[0]
    assert not store.record_genai_preference('comparison-1', 'one', 'two', 'one')[0]
    assert store.get_genai_rankings()[0]['approach_id'] == 'one'
