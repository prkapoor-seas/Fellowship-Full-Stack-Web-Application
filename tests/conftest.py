import os
import tempfile
os.environ.setdefault('ALLOW_SQLITE_TESTS', '1')
_analytics_test_dir = tempfile.TemporaryDirectory(prefix='labsatyale-tests-')
os.environ.setdefault('AB_DB_PATH', os.path.join(_analytics_test_dir.name, 'ab_events.sqlite'))

import pytest
from fellowship import app as flask_app

@pytest.fixture
def app(): 
    """Flask app for testing"""
    flask_app.config["TESTING"] = True
    return flask_app

@pytest.fixture
def client(app):
    """Flask test client"""
    with app.test_client() as client: 
        yield client
