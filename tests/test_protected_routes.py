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
        fellowship.background_jobs, "enqueue",
        lambda key, kind, payload: calls.append((key, kind, payload)),
    )

    response = client.post(
        "/faculty/applications/12/decision", data={"decision": "accepted"}
    )
    assert response.status_code == 302
    assert calls == ["accepted", ("acceptance_email:12", "acceptance_email",
                                   {"application_id": 12, "faculty_net_id": "user1"})]


def test_reaccepting_application_does_not_send_duplicate_email(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship,
        "get_application_decision_details",
        lambda *args: {"status": "accepted"},
    )
    monkeypatch.setattr(
        fellowship,
        "update_application_status",
        lambda *args: (_ for _ in ()).throw(AssertionError("decision must remain locked")),
    )
    monkeypatch.setattr(
        fellowship,
        "send_acceptance_email",
        lambda application: (_ for _ in ()).throw(AssertionError("duplicate email")),
    )

    response = client.post(
        "/faculty/applications/12/decision", data={"decision": "accepted"}
    )
    assert response.status_code == 302


def test_faculty_cannot_reverse_rejected_application(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship,
        "get_application_decision_details",
        lambda *args: {"status": "rejected"},
    )
    monkeypatch.setattr(
        fellowship,
        "update_application_status",
        lambda *args: (_ for _ in ()).throw(AssertionError("decision must remain locked")),
    )

    response = client.post(
        "/faculty/applications/12/decision", data={"decision": "accepted"}
    )
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert any("final decision" in message for _, message in session["_flashes"])


def test_faculty_can_resend_email_for_accepted_application(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    application = {"status": "accepted"}
    calls = []
    monkeypatch.setattr(
        fellowship, "get_application_decision_details", lambda *args: application
    )
    monkeypatch.setattr(fellowship.background_jobs, "retry", lambda key: False)
    monkeypatch.setattr(fellowship.background_jobs, "enqueue",
                        lambda key, kind, payload: calls.append((key, kind, payload)))

    response = client.post("/faculty/applications/12/notify-acceptance")

    assert response.status_code == 302
    assert calls == [("acceptance_email:12", "acceptance_email",
                      {"application_id": 12, "faculty_net_id": "user1"})]


def test_faculty_cannot_send_acceptance_email_for_rejected_application(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship,
        "get_application_decision_details",
        lambda *args: {"status": "rejected"},
    )
    monkeypatch.setattr(
        fellowship,
        "send_acceptance_email",
        lambda *args: (_ for _ in ()).throw(AssertionError("must not send")),
    )

    response = client.post("/faculty/applications/12/notify-acceptance")

    assert response.status_code == 302


class _FellowshipForInsights:
    def get_fellowship_id(self): return 10
    def get_fellowship_name(self): return "Robotics"
    def get_lab_name(self): return "Robotics Lab"
    def get_description(self): return "Build robots"
    def get_class_years(self): return "Senior"
    def get_lab_website(self): return "https://example.edu"


class _FellowshipForApplication(_FellowshipForInsights):
    def get_faculty_name(self): return "Test Faculty"
    def get_formatted_deadline(self): return "Jan 31, 2027"
    def get_stipend(self): return 5000
    def get_minimum_eligibility(self): return "Senior"


def test_ineligible_student_cannot_open_or_submit_application(client, monkeypatch):
    _login(client, monkeypatch, "student")
    monkeypatch.setattr(
        fellowship, "get_fellowship_by_id", lambda fellowship_id: _FellowshipForApplication()
    )
    monkeypatch.setattr(fellowship, "get_eligible_fellowship_ids", lambda net_id: [])

    for method in (client.get, client.post):
        response = method("/fellowships/apply/10")
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/fellowships")
    with client.session_transaction() as session:
        assert any("minimum eligibility" in message for _, message in session["_flashes"])


def test_eligible_student_can_open_application(client, monkeypatch):
    _login(client, monkeypatch, "student")
    monkeypatch.setattr(
        fellowship, "get_fellowship_by_id", lambda fellowship_id: _FellowshipForApplication()
    )
    monkeypatch.setattr(fellowship, "get_eligible_fellowship_ids", lambda net_id: [10])
    monkeypatch.setattr(fellowship, "get_student_applications", lambda net_id: [])
    monkeypatch.setattr(fellowship, "get_student_resume", lambda net_id: None)

    response = client.get("/fellowships/apply/10")
    assert response.status_code == 200
    assert b"Minimum eligibility" in response.data


def test_faculty_insights_cache_hit_skips_ai_and_rate_limit(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship, "get_fellowships_by_faculty", lambda *args: [_FellowshipForInsights()]
    )
    monkeypatch.setattr(
        fellowship,
        "get_student_resume",
        lambda *args: {"data": b"pdf", "filename": "resume.pdf"},
    )
    monkeypatch.setattr(fellowship, "extract_resume_data", lambda *args: {"text": "resume"})
    monkeypatch.setattr(fellowship, "get_cached_ai_result", lambda *args: {"summary": "cached"})
    monkeypatch.setattr(
        fellowship,
        "consume_ai_rate_limit",
        lambda *args: (_ for _ in ()).throw(AssertionError("cache hits are not limited")),
    )
    monkeypatch.setattr(
        fellowship,
        "generate_faculty_insights",
        lambda *args: (_ for _ in ()).throw(AssertionError("cache hits must not call AI")),
    )

    response = client.post("/parse_resume/student1/10")

    assert response.status_code == 200
    assert response.get_json() == {
        "cached": True,
        "profile": {"summary": "cached"},
    }


def test_faculty_insights_returns_retry_after_when_limited(client, monkeypatch):
    _login(client, monkeypatch, "faculty")
    monkeypatch.setattr(
        fellowship, "get_fellowships_by_faculty", lambda *args: [_FellowshipForInsights()]
    )
    monkeypatch.setattr(
        fellowship,
        "get_student_resume",
        lambda *args: {"data": b"pdf", "filename": "resume.pdf"},
    )
    monkeypatch.setattr(fellowship, "extract_resume_data", lambda *args: {"text": "resume"})
    monkeypatch.setattr(fellowship, "get_cached_ai_result", lambda *args: None)
    monkeypatch.setattr(fellowship, "consume_ai_rate_limit", lambda *args: (False, 42))
    monkeypatch.setattr(
        fellowship,
        "generate_faculty_insights",
        lambda *args: (_ for _ in ()).throw(AssertionError("limited calls must not reach AI")),
    )

    response = client.post("/parse_resume/student1/10")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "42"
    assert response.get_json()["retry_after"] == 42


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
