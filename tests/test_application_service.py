import pytest

from web.services.application_service import apply_for_fellowship
from web.exceptions import FellowshipNotFoundError, DuplicateApplicationError
from unittest.mock import Mock
from sqlite3 import OperationalError

def test_fellowship_not_found(monkeypatch):
    monkeypatch.setattr(
        "web.services.application_service.get_fellowship_by_id",
        lambda fellowship_id: None
    )

    with pytest.raises(FellowshipNotFoundError):
        apply_for_fellowship(999999, "abc12", "Test")


def test_successful_application(monkeypatch):
    fake_fellowship = Mock()
    monkeypatch.setattr(
        "web.services.application_service.get_fellowship_by_id",
        lambda fellowship_id: fake_fellowship
    )

    mock_create_application = Mock(return_value=None)
    monkeypatch.setattr("web.services.application_service.create_application",
                        mock_create_application)

    result = apply_for_fellowship(123, "abc12", "Test answer")
    assert result is fake_fellowship
    mock_create_application.assert_called_once_with(
        123, "abc12", "Test answer"
    )

def test_duplicate_application(monkeypatch):
    fake_fellowship = Mock()
    monkeypatch.setattr(
        "web.services.application_service.get_fellowship_by_id",
        lambda fellowship_id: fake_fellowship
    )

    mock_create_application = Mock(
        side_effect=DuplicateApplicationError("Already applied")
    )
    monkeypatch.setattr("web.services.application_service.create_application",
                        mock_create_application)

    with pytest.raises(DuplicateApplicationError):
        apply_for_fellowship(123, "abc12", "Test answer")

    mock_create_application.assert_called_once_with(
            123, "abc12", "Test answer"
        )

def test_unexpected_database_failure(monkeypatch):
    fake_fellowship = Mock()
    monkeypatch.setattr(
        "web.services.application_service.get_fellowship_by_id",
        lambda fellowship_id: fake_fellowship
    )
    mock_create_application = Mock(
        side_effect=OperationalError("database is locked")
    )
    monkeypatch.setattr("web.services.application_service.create_application",
                        mock_create_application)

    with pytest.raises(OperationalError):
        apply_for_fellowship(123, "abc12", "Test answer")

    mock_create_application.assert_called_once_with(
            123, "abc12", "Test answer"
        )

