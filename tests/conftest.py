import pytest
from web import create_app
from web.Users import AuthUser

@pytest.fixture
def app():
    """Flask app for testing"""
    return create_app({"TESTING": True, "SECRET_KEY": "test-secret"})

@pytest.fixture
def client(app):
    """Flask test client"""
    with app.test_client() as client:
        yield client

@pytest.fixture
def student_client(client, monkeypatch):
    student = AuthUser(
        net_id="abc12",
        first_name="Test",
        last_name="Student",
        email="abc12@example.com",
        role="student"
    )

    # Mock the user database lookup
    monkeypatch.setattr(
        "web.auth.get_user_by_netid",
        lambda net_ids: student if net_ids == [student.net_id] else None
    )

    # Populate the session

    with client.session_transaction() as session:
        session["_user_id"] = student.get_id()
        session["_fresh"] = True

    return client