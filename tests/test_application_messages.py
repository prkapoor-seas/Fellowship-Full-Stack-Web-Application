from sqlite3 import connect
from email import message_from_string

import calendar_store
import database
import fellowship
import calendar_worker
import message_mailer
from Users import AuthUser


def _create_database(path):
    with connect(path) as conn:
        conn.executescript('''
            CREATE TABLE users (
                net_id TEXT PRIMARY KEY, first_name TEXT, last_name TEXT,
                email TEXT, role TEXT
            );
            CREATE TABLE labs (lab_num INTEGER PRIMARY KEY, faculty_net_id TEXT, lab_name TEXT);
            CREATE TABLE fellowships (fellowship_id INTEGER PRIMARY KEY, lab_num INTEGER, name TEXT);
            CREATE TABLE applications (
                application_id INTEGER PRIMARY KEY, fellowship_id INTEGER,
                student_net_id TEXT, status TEXT
            );
            INSERT INTO users VALUES
                ('student1', 'Alex', 'Student', 'alex@yale.edu', 'student'),
                ('faculty1', 'Casey', 'Faculty', 'casey@yale.edu', 'faculty'),
                ('other', 'Other', 'Person', 'other@yale.edu', 'student');
            INSERT INTO labs VALUES (1, 'faculty1', 'Robotics Lab');
            INSERT INTO fellowships VALUES (10, 1, 'Robotics Fellowship');
            INSERT INTO applications VALUES (100, 10, 'student1', 'applied');
        ''')


def _queue_interview_invitation():
    assert calendar_store.save_assistant_request(100, 'faculty1', {
        'duration': 30, 'slot_count': 3, 'days_ahead': 7, 'zone_name': 'America/New_York'})
    return database.get_application_conversation(100, 'student1')['messages'][-1]['message_id']


def _login(client, monkeypatch, net_id, role):
    user = AuthUser(net_id, 'Test', 'User', f'{net_id}@yale.edu', role)
    monkeypatch.setattr(fellowship, 'get_user_by_netid', lambda query: user)
    with client.session_transaction() as session:
        session['_user_id'] = net_id
        session['_fresh'] = True


def _csrf(client):
    assert client.get('/messages/100').status_code == 200
    with client.session_transaction() as session:
        return session['_message_csrf_token']


def test_conversation_is_private_and_student_mail_is_skipped(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))

    assert database.get_application_conversation(100, 'other') is None
    assert database.get_message_inbox('other') == []
    assert database.create_application_message(100, 'other', 'Hello') is None

    message_id = database.create_application_message(100, 'student1', 'Hello faculty')
    assert isinstance(message_id, int)
    conversation = database.get_application_conversation(100, 'faculty1')
    assert conversation['messages'][0]['body'] == 'Hello faculty'
    assert conversation['messages'][0]['recipient_net_id'] == 'faculty1'
    assert conversation['messages'][0]['email_status'] == 'skipped'
    assert database.claim_message_email(message_id, 'student1') is None


def test_rejected_application_closes_both_sides_but_keeps_history(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))

    database.create_application_message(100, 'student1', 'Before decision')
    with connect(path) as conn:
        conn.execute("UPDATE applications SET status = 'rejected' WHERE application_id = 100")

    assert database.create_application_message(100, 'student1', 'After') is False
    assert database.create_application_message(100, 'faculty1', 'After') is False
    assert len(database.get_application_conversation(100, 'student1')['messages']) == 1


def test_accepted_application_closes_messages_but_queued_email_can_be_claimed(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    message_id = _queue_interview_invitation()
    with connect(path) as conn:
        conn.execute("UPDATE applications SET status = 'accepted' WHERE application_id = 100")
    assert database.create_application_message(100, 'student1', 'New message') is False
    assert database.create_application_message(100, 'faculty1', 'New message') is False
    assert calendar_store.save_assistant_request(100, 'faculty1', {
        'duration': 30, 'slot_count': 3, 'days_ahead': 7,
        'zone_name': 'America/New_York'}) is False
    email = database.claim_message_email(message_id, 'faculty1')
    assert email['recipient_email'] == 'alex@yale.edu'
    assert 'Connect my calendar' in email['body']
    assert database.claim_message_email(message_id, 'faculty1') is None
    database.finish_message_email(message_id, False)
    assert database.get_application_conversation(100, 'faculty1')['messages'][0]['email_status'] == 'failed'
    assert database.claim_message_email(message_id, 'faculty1') is not None
    database.finish_message_email(message_id, True)
    assert database.get_application_conversation(100, 'student1')['messages'][0]['email_status'] == 'sent'


def test_faculty_decision_in_messages_closes_both_views(client, tmp_path, monkeypatch):
    path = tmp_path / 'message-decision.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    sent = []
    monkeypatch.setattr(fellowship, 'send_acceptance_email',
                        lambda details: sent.append(details['student_email']) or True)
    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    page = client.get('/messages/100').data
    assert b'Accept student' in page and b'Reject student' in page
    url = '/faculty/applications/100/decision'
    assert client.post(url, data={'source': 'messages', 'decision': 'accepted'}).status_code == 400
    response = client.post(url, data={'source': 'messages', 'decision': 'accepted',
                                      'csrf_token': token}, follow_redirects=True)
    assert response.status_code == 200
    assert b'Conversation closed' in response.data
    assert b'New message' not in response.data
    assert b'Accept student' not in response.data
    assert sent == []
    assert calendar_worker.run_next_job() is True
    assert sent == ['alex@yale.edu']
    assert client.post(url, data={'source': 'messages', 'decision': 'rejected',
                                  'csrf_token': token}, follow_redirects=True).status_code == 200
    assert database.get_application_conversation(100, 'faculty1')['status'] == 'accepted'
    _login(client, monkeypatch, 'student1', 'student')
    assert b'conversation is closed' in client.get('/messages/100').data
    assert client.post(url, data={'source': 'messages', 'decision': 'rejected',
                                  'csrf_token': _csrf(client)}).status_code == 302
    assert database.get_application_conversation(100, 'student1')['status'] == 'accepted'


def test_reject_from_messages_closes_student_thread(client, tmp_path, monkeypatch):
    path = tmp_path / 'message-rejection.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    response = client.post('/faculty/applications/100/decision', data={
        'source': 'messages', 'decision': 'rejected', 'csrf_token': _csrf(client),
    }, follow_redirects=True)
    assert b'conversation is closed' in response.data
    assert database.get_application_conversation(100, 'faculty1')['status'] == 'rejected'
    _login(client, monkeypatch, 'student1', 'student')
    assert b'New message' not in client.get('/messages/100').data


def test_student_post_is_in_app_only_and_escaped(client, tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    _login(client, monkeypatch, 'student1', 'student')
    monkeypatch.setattr(fellowship, 'send_message_email', lambda _: (_ for _ in ()).throw(AssertionError('SMTP called')))

    response = client.post('/messages/100', data={
        'body': '<script>alert(1)</script>', 'csrf_token': _csrf(client),
    }, follow_redirects=True)
    assert response.status_code == 200
    assert b'&lt;script&gt;alert(1)&lt;/script&gt;' in response.data
    assert b'Message sent to the faculty inbox' in response.data


def test_message_post_requires_form_token(client, tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    _login(client, monkeypatch, 'student1', 'student')
    assert client.post('/messages/100', data={'body': 'Forged'}).status_code == 400
    assert database.get_application_conversation(100, 'student1')['messages'] == []


def test_faculty_reply_stays_in_app_and_rejection_disables_composer(client, tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    _login(client, monkeypatch, 'faculty1', 'faculty')
    monkeypatch.setattr(fellowship, 'send_message_email', lambda _: (_ for _ in ()).throw(AssertionError('SMTP called in request')))

    response = client.post('/messages/100', data={
        'body': 'Please interview', 'csrf_token': _csrf(client),
    }, follow_redirects=True)
    assert response.status_code == 200
    assert b'Message sent to the student inbox' in response.data
    message = database.get_application_conversation(100, 'student1')['messages'][0]
    assert message['body'] == 'Please interview'
    assert message['email_status'] == 'skipped'
    assert not database.queue_message_email_retry(100, message['message_id'], 'faculty1')
    assert message_mailer.deliver_next_email() is False

    with connect(path) as conn:
        conn.execute("UPDATE applications SET status = 'rejected' WHERE application_id = 100")
    response = client.get('/messages/100')
    assert b'conversation is closed' in response.data
    assert b'New message' not in response.data
    response = client.post('/messages/100', data={
        'body': 'No longer allowed', 'csrf_token': _csrf(client),
    }, follow_redirects=True)
    assert b'conversation is closed' in response.data
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 1


def test_sender_can_delete_own_message_but_other_person_cannot(client, tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    message_id = database.create_application_message(100, 'student1', 'Remove me')

    _login(client, monkeypatch, 'faculty1', 'faculty')
    token = _csrf(client)
    assert client.post(f'/messages/100/{message_id}/delete', data={'csrf_token': token}).status_code == 404
    assert len(database.get_application_conversation(100, 'faculty1')['messages']) == 1

    _login(client, monkeypatch, 'student1', 'student')
    token = _csrf(client)
    response = client.post(f'/messages/100/{message_id}/delete', data={'csrf_token': token}, follow_redirects=True)
    assert response.status_code == 200
    assert b'Message deleted from the conversation' in response.data
    assert database.get_application_conversation(100, 'faculty1')['messages'] == []


def test_deleting_queued_message_prevents_worker_email(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    message_id = _queue_interview_invitation()
    assert database.delete_application_message(100, message_id, 'faculty1') is True
    monkeypatch.setattr(message_mailer, 'send_message_email', lambda _: (_ for _ in ()).throw(AssertionError('deleted email sent')))
    assert message_mailer.deliver_next_email() is False


def test_sender_can_delete_after_rejection(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    message_id = database.create_application_message(100, 'student1', 'Old note')
    with connect(path) as conn:
        conn.execute("UPDATE applications SET status = 'rejected' WHERE application_id = 100")
    assert database.delete_application_message(100, message_id, 'student1') is True
    assert database.get_application_conversation(100, 'student1')['messages'] == []


def test_existing_message_table_gets_worker_lease_column(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    with connect(path) as conn:
        conn.execute('''CREATE TABLE application_messages (
            message_id INTEGER PRIMARY KEY, application_id INTEGER,
            sender_net_id TEXT, recipient_net_id TEXT, body TEXT,
            created_at DATETIME, email_status TEXT
        )''')
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    assert database.get_application_conversation(100, 'student1')['messages'] == []
    with connect(path) as conn:
        columns = {row[1] for row in conn.execute('PRAGMA table_info(application_messages)')}
    assert 'email_claimed_at' in columns


def test_worker_recovers_message_claimed_before_lease_migration(tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    message_id = _queue_interview_invitation()
    with connect(path) as conn:
        conn.execute("UPDATE application_messages SET email_status = 'sending' WHERE message_id = ?",
                     (message_id,))
    assert database.claim_next_message_email()['message_id'] == message_id


def test_failed_email_can_be_requeued_without_smtp_in_request(client, tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    message_id = _queue_interview_invitation()
    database.claim_message_email(message_id, 'faculty1')
    database.finish_message_email(message_id, False)
    _login(client, monkeypatch, 'faculty1', 'faculty')
    response = client.post(f'/messages/100/{message_id}/retry-email',
                           data={'csrf_token': _csrf(client)}, follow_redirects=True)
    assert response.status_code == 200
    assert b'Email copy queued for another attempt' in response.data
    assert database.get_application_conversation(100, 'faculty1')['messages'][0]['email_status'] == 'pending'


def test_unauthorized_user_cannot_read_or_send(client, tmp_path, monkeypatch):
    path = tmp_path / 'messages.sqlite'
    _create_database(path)
    monkeypatch.setattr(database, '_DATABASE_URL', str(path))
    _login(client, monkeypatch, 'other', 'student')

    assert client.get('/messages/100').status_code == 404
    assert client.post('/messages/100', data={'body': 'Hello'}).status_code == 404
    assert b'Robotics Fellowship' not in client.get('/messages').data


def test_student_email_contains_the_message_body(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent['server'] = (host, port, timeout)

        def starttls(self):
            pass

        def login(self, user, password):
            pass

        def sendmail(self, sender, recipient, raw_message):
            sent['recipient'] = recipient
            sent['raw_message'] = raw_message

        def quit(self):
            pass

    monkeypatch.setenv('SMTP_EMAIL', 'sender@example.com')
    monkeypatch.setenv('SMTP_PASSWORD', 'password')
    monkeypatch.setattr(fellowship.smtplib, 'SMTP', FakeSMTP)
    assert fellowship.send_message_email({
        'recipient_email': 'alex@yale.edu',
        'sender_name': 'Casey',
        'fellowship_name': 'Robotics Fellowship',
        'body': 'Please interview tomorrow',
    }) is True
    assert sent['recipient'] == 'alex@yale.edu'
    email = message_from_string(sent['raw_message'])
    assert 'Please interview tomorrow' in email.get_payload()[0].get_payload(decode=True).decode()
