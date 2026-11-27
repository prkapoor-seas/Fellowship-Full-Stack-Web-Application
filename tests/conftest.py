import pytest
from web import create_app

@pytest.fixture
def app():
    """Flask app for testing"""
    return create_app({"TESTING": True, "SECRET_KEY": "test-secret"})

@pytest.fixture
def client(app):
    """Flask test client"""
    with app.test_client() as client:
        yield client
