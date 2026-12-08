from Users import AuthUser

import fellowship


def _login(client, monkeypatch, role):
    user = AuthUser("user1", "Test", "User", "test@yale.edu", role)
    monkeypatch.setattr(fellowship, "get_user_by_netid", lambda query: user)
    with client.session_transaction() as session:
        session["_user_id"] = user.net_id
        session["_fresh"] = True
    return user


def test_student_cannot_open_faculty_applicants(client, monkeypatch):
    _login(client, monkeypatch, "student")
    response = client.get("/faculty/applicants")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/index")


def test_anonymous_user_is_sent_to_login_for_recommendations(client):
    response = client.get("/recommendations")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_recommendations_prompt_for_resume_when_missing(client, monkeypatch):
    _login(client, monkeypatch, "student")
    monkeypatch.setattr(fellowship, "get_student_resume", lambda net_id: None)
    monkeypatch.setattr(
        fellowship,
        "get_student_academic_info",
        lambda net_id: {"academic_standing": "Senior", "standing_display": "Senior"},
    )

    response = client.get("/recommendations")
    assert response.status_code == 200
    assert b"Upload your r\xc3\xa9sum\xc3\xa9" in response.data


def test_recommendation_post_without_resume_redirects_with_warning(client, monkeypatch):
    _login(client, monkeypatch, "student")
    monkeypatch.setattr(fellowship, "get_student_resume", lambda net_id: None)
    monkeypatch.setattr(fellowship, "get_student_academic_info", lambda net_id: {})

    response = client.post("/recommendations")
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert any("Upload a résumé" in message for _, message in session["_flashes"])


def test_faculty_acceptance_updates_status_and_sends_email(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    calls = []
    details = {
        "status": "applied",
        "student_first_name": "Alex",
        "student_email": "alex@yale.edu",
        "fellowship_name": "Robotics",
        "lab_name": "Robotics Lab",
    }
    monkeypatch.setattr(
        fellowship, "get_application_decision_details", lambda application_id, faculty_id: details
    )
    monkeypatch.setattr(
        fellowship,
        "update_application_status",
        lambda application_id, faculty_id, decision: calls.append(decision) or True,
    )
    monkeypatch.setattr(
        fellowship, "send_acceptance_email", lambda application: calls.append("email") or True
    )

    response = client.post(
        "/faculty/applications/12/decision", data={"decision": "accepted"}
    )
    assert response.status_code == 302
    assert calls == ["accepted", "email"]


def test_reaccepting_application_does_not_send_duplicate_email(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship,
        "get_application_decision_details",
        lambda *args: {"status": "accepted"},
    )
    monkeypatch.setattr(fellowship, "update_application_status", lambda *args: True)
    monkeypatch.setattr(
        fellowship,
        "send_acceptance_email",
        lambda application: (_ for _ in ()).throw(AssertionError("duplicate email")),
    )

    response = client.post(
        "/faculty/applications/12/decision", data={"decision": "accepted"}
    )
    assert response.status_code == 302


def test_invalid_faculty_decision_does_not_update_database(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship,
        "update_application_status",
        lambda *args: (_ for _ in ()).throw(AssertionError("must not update")),
    )
    response = client.post(
        "/faculty/applications/12/decision", data={"decision": "maybe"}
    )
    assert response.status_code == 302
