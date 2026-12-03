from unittest.mock import Mock

from web.services.application_service import apply_for_fellowship


def test_successful_application_route(student_client, monkeypatch):
    fake_fellowship = Mock()

    # Mock apply_for_fellowship
    mock_apply = Mock(return_value=fake_fellowship)
    monkeypatch.setattr("web.fellowship.apply_for_fellowship", mock_apply)

    # Mock render_template
    mock_render = Mock(return_value="Application successful")
    monkeypatch.setattr("web.fellowship.render_template", mock_render)

    # Send POST request
    response = student_client.post(
        "/fellowships/apply/123",
        data={"questions": "Test answer"}
    )

    # Verify HTTP status code
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "Application successful"

    # Verify service arguments
    mock_apply.assert_called_once_with(
        123, "abc12", "Test answer"
    )

    # Verify template rendering arguments
    mock_render.assert_called_once_with(
        "apply_success.html",
        fellowship=fake_fellowship
    )

