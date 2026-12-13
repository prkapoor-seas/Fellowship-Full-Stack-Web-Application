from pathlib import Path

from flask import render_template
from flask_login import AnonymousUserMixin

from Users import AuthUser
from fellowship import app


def test_every_page_header_uses_shared_navigation():
    templates = Path(__file__).parents[1] / "web" / "templates"
    pages = [path for path in templates.glob("*.html")
             if '<header class="topbar">' in path.read_text()]
    assert pages
    for page in pages:
        assert '{% include "_nav.html" %}' in page.read_text(), page.name


def test_messages_link_appears_only_for_logged_in_students_and_faculty():
    users = [
        AuthUser("student1", "Test", "Student", "student@yale.edu", "student"),
        AuthUser("faculty1", "Test", "Faculty", "faculty@yale.edu", "faculty"),
    ]
    with app.test_request_context("/messages/100"):
        for user in users:
            html = render_template("_nav.html", current_user=user)
            assert 'href="/messages"' in html
            assert 'href="/messages" class="active"' in html
        anonymous = render_template("_nav.html", current_user=AnonymousUserMixin())
        assert 'href="/messages"' not in anonymous
