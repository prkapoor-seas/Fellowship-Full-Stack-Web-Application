from contextlib import closing
from functools import wraps
from pathlib import Path
from db_connection import connect

import uuid
import json
import hashlib
import random
import re
import secrets
import hmac
import logging
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlencode, quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pymupdf
from itsdangerous import URLSafeTimedSerializer
from flask import Flask, request, make_response, redirect, url_for, flash, Response, jsonify
from flask import render_template, session, send_file, current_app, g
from database import get_faculty_information, get_labs_information, get_fellowship_information, \
    get_user_by_netid_password, get_user_by_netid, get_fellowship_by_id, get_student_applications, \
    get_fellowships_by_faculty, get_fellowship_applicants, get_student_resume, update_student_resume, \
    update_application_status, get_application_decision_details, get_user_by_email, \
    get_student_academic_info, get_eligible_fellowship_ids, \
    save_fellowship, unsave_fellowship, get_saved_fellowship_ids, is_fellowship_saved, get_saved_fellowships, \
    delete_application, delete_fellowship, get_notification_subscribers, \
    subscribe_to_notifications, unsubscribe_from_notifications, is_subscribed, get_applied_fellowships, \
    get_cached_ai_result, cache_ai_result, consume_ai_rate_limit, \
    create_description_comparison, get_description_comparison, mark_description_preference
from database import (
    get_application_conversation, get_message_inbox, create_application_message,
    queue_message_email_retry, delete_application_message,
)
import analytics_client
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import io
import os

from dotenv import load_dotenv

from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
import smtplib

import requests
import calendar_agent
import calendar_store
import calendar_assistant
import message_assistant
import background_jobs
from bs4 import BeautifulSoup
from resume_insights_chain import (
    AI_PROMPT_VERSION,
    generate_faculty_insights,
    generate_student_recommendations,
)
from fellowship_description_chain import (
    APPROACHES as DESCRIPTION_APPROACHES,
    PROMPT_VERSION as DESCRIPTION_PROMPT_VERSION,
    approach_metadata as description_approach_metadata,
    generate_fellowship_description,
)

# Load secrets from .env (gitignored). Copy .env.example to .env and fill it in.
load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("APP_SECRET_KEY")
if not app.secret_key:
    raise RuntimeError(
        "APP_SECRET_KEY is not set. Copy .env.example to .env and set a value "
        "(generate one with: python -c \"import secrets; print(secrets.token_hex(32))\")."
    )
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

AI_RATE_LIMITS = {
    'faculty_insights': (10, 60),
    'student_recommendations': (3, 60 * 60),
    'fellowship_description': (10, 60 * 60),
    'message_reply': (15, 60 * 60),
    'calendar_offer_draft': (15, 60 * 60),
}


def _ai_cache_key(operation, resume_data, payload):
    """Hash every input that can materially change a generated result."""
    digest = hashlib.sha256()
    digest.update(operation.encode())
    digest.update(b'\0')
    digest.update(AI_PROMPT_VERSION.encode())
    digest.update(b'\0')
    digest.update(os.environ.get('GEMINI_MODEL', 'gemini-3.5-flash-lite').encode())
    digest.update(b'\0')
    digest.update(resume_data)
    digest.update(b'\0')
    digest.update(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode())
    return digest.hexdigest()


def _calendar_cache_key(operation, payload):
    return _ai_cache_key(operation, b'', {
        'calendar_prompt_version': calendar_agent.PROMPT_VERSION,
        **payload,
    })


def _faculty_insights_context(fellowship):
    return {
        "position_title": fellowship.get_fellowship_name(),
        "lab_name": fellowship.get_lab_name(),
        "position_description": fellowship.get_description(),
        "eligible_class_years": fellowship.get_class_years(),
        "lab_website": fellowship.get_lab_website(),
    }

@app.before_request
def _ensure_visitor_id():
    """
    Give every visitor a stable opaque id (a year-long cookie). The Analytics
    service uses it to assign and track A/B variants; see analytics_client.py.
    """
    if request.endpoint == "static":
        return
    visitor_id = request.cookies.get("visitor_id")
    g.visitor_id = visitor_id or uuid.uuid4().hex
    g.visitor_id_is_new = visitor_id is None


@app.after_request
def _persist_visitor_id(response):
    if g.get("visitor_id_is_new"):
        response.set_cookie(
            "visitor_id", g.visitor_id,
            max_age=60 * 60 * 24 * 365, samesite="Lax", httponly=True,
        )
    return response


@app.after_request
def _tag_app_version(response):
    """
    Report which release served the request (set per Deployment in k8s/), so
    canary traffic can be told apart from stable traffic.
    """
    response.headers["X-App-Version"] = os.environ.get("APP_VERSION", "dev")
    return response

@login_manager.user_loader
def load_user(net_id):
    return get_user_by_netid([net_id])


def role_required(*roles):
    """
    Restrict a view to authenticated users whose role is one of `roles`.

    Anonymous users are sent through Flask-Login's login flow; authenticated
    users with the wrong role are flashed a message and redirected home. The
    check runs before the view body, so POST handlers are covered too.
    """
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                flash("You do not have permission to access this page.", "danger")
                return redirect(url_for('index'))
            return view(*args, **kwargs)
        return wrapped
    return decorator

@app.route('/', methods=['GET'])
@app.route('/index', methods=['GET'])
def index():
    variant = analytics_client.get_variant("signup_box_test", g.visitor_id)
    analytics_client.log_event("variation_presented", "signup_box_test", g.visitor_id, variant)
    html = render_template('index.html', variant=variant)  # Can get token with cas.token
    response = make_response(html)
    return response

@app.route('/faculty')
def faculty():
    q = (request.args.get('q') or "").strip()
    f= get_faculty_information(q)
    fellowship_id = _get_faculty_fellowship_id() if current_user.is_authenticated and current_user.role == 'faculty' else None
    return render_template('faculty.html', faculty_list=f, q=q, fellowship_id=fellowship_id)

@app.route('/labs')
def labs():
    q = (request.args.get('q') or "").strip()
    l = get_labs_information(q)
    fellowship_id = _get_faculty_fellowship_id() if current_user.is_authenticated and current_user.role == 'faculty' else None
    return render_template('labs.html', labs_list=l, q=q, fellowship_id=fellowship_id)

@app.route('/fellowships')
def fellowships():
    q = (request.args.get('q') or "").strip()
    f = get_fellowship_information(q)
    fellowship_id = _get_faculty_fellowship_id() if current_user.is_authenticated and current_user.role == 'faculty' else None
    saved_ids = get_saved_fellowship_ids(current_user.net_id) if current_user.is_authenticated and current_user.role == 'student' else []
    applied_ids = get_applied_fellowships(current_user.net_id) if current_user.is_authenticated and current_user.role == 'student' else []
    eligible_ids = get_eligible_fellowship_ids(current_user.net_id) if current_user.is_authenticated and current_user.role == 'student' else []
    return render_template(
        'fellowships.html',
        fellowships_list=f,
        q=q,
        fellowship_id=fellowship_id,
        saved_fellowship_ids=saved_ids,
        applied_fellowship_ids=applied_ids,
        eligible_fellowship_ids=eligible_ids,
    )

@app.route('/save/<int:fellowship_id>', methods=['POST'])
@login_required
def toggle_save(fellowship_id):
    is_saved = is_fellowship_saved(current_user.net_id, fellowship_id)
    if is_saved:
        unsave_fellowship(current_user.net_id, fellowship_id)
        return jsonify({'success': True, 'saved': False})
    else:
        success = save_fellowship(current_user.net_id, fellowship_id)
        return jsonify({'success': success, 'saved': True})

@app.route('/saved_fellowships')
@login_required
def saved_fellowships():
    saved_list = get_saved_fellowships(current_user.net_id)
    fellowship_id = None
    saved_ids = get_saved_fellowship_ids(current_user.net_id)
    applied_ids = get_applied_fellowships(current_user.net_id)
    eligible_ids = get_eligible_fellowship_ids(current_user.net_id)
    return render_template(
        'saved_fellowships.html',
        fellowships_list=saved_list,
        fellowship_id=fellowship_id,
        saved_fellowship_ids=saved_ids,
        applied_fellowship_ids=applied_ids,
        eligible_fellowship_ids=eligible_ids,
    )


def _is_class_year_eligible(fellowship, class_year):
    if not class_year:
        return True
    class_year_labels = {
        '2026': 'senior',
        '2027': 'junior',
        '2028': 'sophomore',
        '2029': 'freshman',
    }
    normalized_year = str(class_year).strip().lower()
    student_years = {normalized_year, class_year_labels.get(normalized_year, normalized_year)}
    eligible_years = {
        value.strip().lower()
        for value in fellowship.get_class_years().split(',')
        if value.strip()
    }
    eligible_years.update(
        class_year_labels.get(value, value) for value in tuple(eligible_years)
    )
    return bool(student_years & eligible_years)


@app.route('/recommendations', methods=['GET', 'POST'])
@role_required('student')
def recommendations():
    resume_info = get_student_resume(current_user.net_id)
    academic_info = get_student_academic_info(current_user.net_id) or {}
    recommendation_results = None
    recommended_fellowships = []

    if request.method == 'POST':
        if not resume_info:
            flash("Upload a résumé before generating recommendations.", "warning")
            return redirect(url_for('recommendations'))

        applied_ids = set(get_applied_fellowships(current_user.net_id))
        eligible_ids = set(get_eligible_fellowship_ids(current_user.net_id))
        available = [
            fellowship for fellowship in get_fellowship_information()
            if fellowship.get_fellowship_id() not in applied_ids
            and fellowship.get_fellowship_id() in eligible_ids
        ]

        if not available:
            flash("There are no eligible unapplied fellowships to recommend right now.", "warning")
        else:
            contexts = [
                {
                    'fellowship_id': fellowship.get_fellowship_id(),
                    'position_title': fellowship.get_fellowship_name(),
                    'lab_name': fellowship.get_lab_name(),
                    'position_description': fellowship.get_description(),
                    'eligible_class_years': fellowship.get_class_years(),
                    'deadline': fellowship.get_formatted_deadline(),
                }
                for fellowship in available
            ]

            try:
                parsed_resume = extract_resume_data(
                    resume_info['data'], resume_info['filename']
                )
                cache_key = _ai_cache_key(
                    'student_recommendations', resume_info['data'], contexts
                )
                recommendation_results = get_cached_ai_result(cache_key)
                if recommendation_results is None:
                    limit, window = AI_RATE_LIMITS['student_recommendations']
                    allowed, retry_after = consume_ai_rate_limit(
                        current_user.net_id,
                        'student_recommendations',
                        limit,
                        window,
                    )
                    if not allowed:
                        minutes = max(1, (retry_after + 59) // 60)
                        flash(
                            f"AI recommendation limit reached. Try again in about {minutes} minute(s).",
                            "warning",
                        )
                        return redirect(url_for('recommendations'))
                    recommendation_results = generate_student_recommendations(
                        parsed_resume, contexts
                    )
                    cache_ai_result(
                        cache_key,
                        'student_recommendations',
                        current_user.net_id,
                        recommendation_results,
                    )

                fellowship_by_id = {
                    fellowship.get_fellowship_id(): fellowship
                    for fellowship in available
                }
                seen_ids = set()
                for recommendation in recommendation_results.get('recommendations', [])[:5]:
                    fellowship_id = recommendation.get('fellowship_id')
                    fellowship = fellowship_by_id.get(fellowship_id)
                    if fellowship and fellowship_id not in seen_ids:
                        recommended_fellowships.append({
                            'fellowship': fellowship,
                            'recommendation': recommendation,
                        })
                        seen_ids.add(fellowship_id)
            except (ValueError, pymupdf.FileDataError):
                flash("Unable to extract readable content from your résumé.", "danger")
            except Exception:
                app.logger.exception(
                    "Unable to generate fellowship recommendations for %s",
                    current_user.net_id
                )
                flash("Recommendations are temporarily unavailable. Please try again.", "danger")

    return render_template(
        'recommendations.html',
        resume_info=resume_info,
        academic_info=academic_info,
        recommendation_results=recommendation_results,
        recommended_fellowships=recommended_fellowships,
    )

@app.route('/application/<int:fellowship_id>/withdraw', methods=['POST'])
@role_required('student')
def withdraw_application(fellowship_id):
    net_id = current_user.net_id
    if delete_application(fellowship_id, net_id):
        flash("Application withdrawn successfully.", "success")
    else:
        flash("Accepted or rejected applications cannot be withdrawn or submitted again.", "warning")
    return redirect(url_for('applications'))

@app.route('/fellowship/<int:fellowship_id>/delete', methods=['POST'])
@role_required('faculty')
def delete_fellowship_route(fellowship_id):
    owned_ids = {f.fellowship_id for f in get_fellowships_by_faculty(current_user.net_id)}
    if fellowship_id not in owned_ids:
        flash("You can only delete your own fellowships.", "danger")
        return redirect(url_for('faculty_all_applicants'))

    fellowship = get_fellowship_by_id(fellowship_id)
    if delete_fellowship(fellowship_id):
        flash(f"Fellowship '{fellowship.get_fellowship_name()}' has been removed.", "success")
    else:
        flash("Error deleting fellowship. Please try again.", "danger")

    return redirect(url_for('faculty_all_applicants'))


def _get_faculty_fellowship_id():
    faculty_net_id = current_user.net_id
    fellowships = get_fellowships_by_faculty(faculty_net_id)
    if fellowships:
        return fellowships[0].fellowship_id
    return None


def _build_fellowship_data(faculty_net_id, fellowships):
    fellowship_data = []
    for fellowship in fellowships:
        applicants = get_fellowship_applicants(faculty_net_id, fellowship.fellowship_id)
        fellowship_data.append({
            'fellowship': fellowship,
            'applicants': applicants,
        })

    return fellowship_data


@app.route('/faculty/applicants')
@role_required('faculty')
def faculty_all_applicants():
    """
    Gets all students who have applied to fellowships
    """
    faculty_net_id = current_user.net_id
    fellowships = get_fellowships_by_faculty(faculty_net_id)
    
    fellowship_data = _build_fellowship_data(faculty_net_id, fellowships)

    return render_template('fellowship_applicants.html', fellowship_data=fellowship_data)


@app.route('/faculty/applications/<int:application_id>/decision', methods=['POST'])
@role_required('faculty')
def decide_application(application_id):
    from_messages = request.form.get('source') == 'messages'
    destination = (url_for('application_messages', application_id=application_id)
                   if from_messages else url_for('faculty_all_applicants'))
    if from_messages and not _valid_message_csrf():
        return 'Invalid form token', 400
    decision = request.form.get('decision', '').lower()
    if decision not in {'accepted', 'rejected'}:
        flash("Choose Accept or Reject.", "danger")
        return redirect(destination)

    application = get_application_decision_details(application_id, current_user.net_id)
    if not application:
        flash("Application not found or you do not have permission to update it.", "danger")
        return redirect(destination)

    if application['status'] in {'accepted', 'rejected'}:
        flash("This application already has a final decision and cannot be changed.", "warning")
        return redirect(destination)

    if update_application_status(application_id, current_user.net_id, decision):
        flash(f"Application {decision}.", "success")
        if decision == 'rejected':
            conversation = get_application_conversation(application_id, current_user.net_id)
            offers = calendar_store.offers_for_application(application_id, current_user.net_id)
            meeting = next((offer for offer in offers or []
                            if offer['status'] in ('booked', 'cancel_pending')), None)
            if meeting and calendar_store.begin_cancellation(
                    application_id, meeting['offer_id'], current_user.net_id):
                background_jobs.enqueue(
                    f'calendar_cancel:{meeting["offer_id"]}', 'calendar_cancel',
                    {'application_id': application_id, 'offer_id': meeting['offer_id'],
                     'faculty_net_id': current_user.net_id})
                flash('Interview cancellation queued. Its status is shown in Messages.', 'success')
            booking = next((offer for offer in offers or []
                            if offer['status'] == 'booking'), None)
            if booking:
                key = f'calendar_book:{booking["offer_id"]}'
                if not background_jobs.retry(key):
                    background_jobs.enqueue(key, 'calendar_book',
                                            {'application_id': application_id,
                                             'offer_id': booking['offer_id']})
                flash('The pending booking will be checked and cancelled.', 'success')
        if decision == 'accepted' and application and application['status'] != 'accepted':
            background_jobs.enqueue(
                f'acceptance_email:{application_id}', 'acceptance_email',
                {'application_id': application_id, 'faculty_net_id': current_user.net_id})
            flash('Acceptance email queued for delivery.', 'success')
    else:
        flash("Application not found or you do not have permission to update it.", "danger")

    return redirect(destination)


@app.route('/faculty/applications/<int:application_id>/notify-acceptance', methods=['POST'])
@role_required('faculty')
def notify_application_acceptance(application_id):
    """Retry an acceptance notification without changing the final decision."""
    application = get_application_decision_details(application_id, current_user.net_id)
    if not application:
        flash("Application not found or you do not have permission to notify it.", "danger")
    elif application['status'] != 'accepted':
        flash("Only accepted applicants can receive an acceptance notification.", "warning")
    else:
        key = f'acceptance_email:{application_id}'
        if not background_jobs.retry(key):
            background_jobs.enqueue(key, 'acceptance_email',
                                    {'application_id': application_id,
                                     'faculty_net_id': current_user.net_id})
        flash('Acceptance email queued if it has not already been sent.', 'success')

    return redirect(url_for('faculty_all_applicants'))

@app.route('/faculty/fellowship/<int:fellowship_id>/applicants')
@role_required('faculty')
def faculty_fellowship_applicants(fellowship_id):
    return redirect(url_for('faculty_all_applicants'))

# apply for fellowships
@app.route('/fellowships/apply/<int:fellowship_id>', methods=['GET', 'POST'])
@role_required('student')
def apply_fellowship(fellowship_id):
    fellowship = get_fellowship_by_id(fellowship_id)
    if not fellowship:
        return "Fellowship not found", 404

    eligible_ids = set(get_eligible_fellowship_ids(current_user.net_id))
    if fellowship_id not in eligible_ids:
        flash(
            f"You do not meet the minimum eligibility requirement ({fellowship.get_minimum_eligibility()}) for this fellowship.",
            "warning",
        )
        return redirect(url_for('fellowships'))

    if request.method == 'POST':
        resume_info = get_student_resume(current_user.net_id)

        student_net_id = current_user.net_id
        questions = request.form.get('questions', '')

        with connect('labsatyale.sqlite', isolation_level=None, uri=True) as conn:
            with closing(conn.cursor()) as cursor:
                try:
                    cursor.execute("""
                                   INSERT INTO applications (fellowship_id, student_net_id, questions)
                                   VALUES (?, ?, ?)
                               """, (fellowship_id, student_net_id, questions))
                    conn.commit()
                except Exception as e:
                    return "You have already applied to this fellowship."

        return render_template("apply_success.html", fellowship=fellowship)
    else:
        # get fellowship_by_id
        student_net_id = current_user.net_id
        apps = get_student_applications(student_net_id)
        found = False
        for app in apps:
            if app.get_fellowship_id() == fellowship_id:
                found = True
                break
        if found:
            return render_template("applied.html", fellowship=fellowship)
        else:
            resume_info = get_student_resume(current_user.net_id)

            return render_template("apply_fellowship.html", fellowship=fellowship, resume_info=resume_info)

def generate_student_profile(parsed_content, fellowship):
    return generate_faculty_insights(
        parsed_content, _faculty_insights_context(fellowship)
    )

def extract_resume_data(resume_data, resume_filename):
    extension = Path(resume_filename).suffix.lower()

    if extension != ".pdf":
        raise ValueError("Unsupported file format")

    if not resume_data:
        raise ValueError("Resume is empty")

    text = []
    links = []

    with pymupdf.open(
        stream=resume_data,
        filetype="pdf"
    ) as document:

        for page in document:

            text.append(page.get_text(sort=True))

            for link in page.get_links():

                if link.get("uri"):
                    links.append({
                        "label": page.get_textbox(
                            link["from"]
                        ).strip(),
                        "url": link["uri"]
                    })

    extracted_text = "\n".join(text)

    if not extracted_text.strip():
        raise ValueError("No text could be extracted")

    return {
        "text": extracted_text,
        "links": links
    }

@app.route('/parse_resume/<student_net_id>/<int:fellowship_id>', methods=['POST'])
@role_required('faculty')
def parse_resume(student_net_id, fellowship_id):

    faculty_fellowships = get_fellowships_by_faculty(current_user.net_id)
    fellowship = next(
        (item for item in faculty_fellowships
         if item.get_fellowship_id() == fellowship_id),
        None
    )

    if not fellowship:
        return jsonify({"error": "Fellowship not found."}), 404

    resume_info = get_student_resume(student_net_id)

    if not resume_info:
        return jsonify({
            "error": "No resume uploaded by this student."
        }), 404

    resume_data = resume_info['data']
    filename = resume_info['filename']

    try:
        parsed_content = extract_resume_data(
            resume_data,
            filename
        )
        context = _faculty_insights_context(fellowship)
        cache_key = _ai_cache_key('faculty_insights', resume_data, context)
        student_profile = get_cached_ai_result(cache_key)
        cache_hit = student_profile is not None

        if not cache_hit:
            limit, window = AI_RATE_LIMITS['faculty_insights']
            allowed, retry_after = consume_ai_rate_limit(
                current_user.net_id, 'faculty_insights', limit, window
            )
            if not allowed:
                response = jsonify({
                    "error": "AI insight limit reached. Please try again shortly.",
                    "retry_after": retry_after,
                })
                response.headers['Retry-After'] = str(retry_after)
                return response, 429
            student_profile = generate_faculty_insights(parsed_content, context)
            cache_ai_result(
                cache_key,
                'faculty_insights',
                current_user.net_id,
                student_profile,
            )

        return jsonify({"profile": student_profile, "cached": cache_hit})

    except (ValueError, pymupdf.FileDataError):
        return jsonify({
            "error": "Unable to extract readable content from this resume."
        }), 422
    except Exception:
        app.logger.exception("Unable to generate AI insights for %s", student_net_id)
        return jsonify({
            "error": "The AI insights service is unavailable. Please try again."
        }), 502



@app.route('/view-resume/<student_net_id>')
@role_required('faculty')
def view_resume_student(student_net_id):

    resume_info = get_student_resume(student_net_id)

    if not resume_info:
        return "No resume uploaded by this student.", 404

    resume_data = resume_info['data']
    filename = resume_info['filename']

    return Response(
        resume_data,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"inline; filename={filename}"}
    )


def send_message_email(message):
    """Email a faculty message to its student recipient."""
    smtp_email = os.environ.get('SMTP_EMAIL')
    smtp_password = os.environ.get('SMTP_PASSWORD')
    if not smtp_email or not smtp_password:
        return False

    email = MIMEMultipart()
    email['From'] = smtp_email
    email['To'] = message['recipient_email']
    email['Subject'] = f"LabsAtYale message: {message['fellowship_name']}"
    email.attach(MIMEText(
        f"{message['sender_name']} sent you a message about "
        f"{message['fellowship_name']}:\n\n{message['body']}\n\n"
        "Sign in to LabsAtYale to reply.",
        'plain', 'utf-8',
    ))
    smtp = None
    try:
        smtp = smtplib.SMTP('smtp.gmail.com', 587, timeout=10)
        smtp.starttls()
        smtp.login(smtp_email, smtp_password)
        smtp.sendmail(smtp_email, message['recipient_email'], email.as_string())
        return True
    except Exception:
        logging.getLogger(__name__).exception('Could not send application message email')
        return False
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                pass


def _message_csrf_token():
    if '_message_csrf_token' not in session:
        session['_message_csrf_token'] = secrets.token_urlsafe(32)
    return session['_message_csrf_token']


def _valid_message_csrf():
    return hmac.compare_digest(request.form.get('csrf_token', ''), _message_csrf_token())


def _latest_student_availability_note(conversation):
    prefix = 'Interview times declined. Please propose new times.'
    relevant = []
    for message in conversation['messages'][-12:]:
        if message['sender_net_id'] != conversation['student_net_id']:
            continue
        body = message['body'].strip()
        if body.startswith(prefix):
            note = body.partition('Note from student: ')[2].strip()
            if note:
                relevant.append(note)
        elif (re.search(r'\b(?:available|free|open|can (?:do|meet)|'
                        r'could (?:do|meet)|works?|good for me|how about|'
                        r'after|post|from|between|busy|cannot meet|can.t meet)\b',
                        body, re.IGNORECASE)
              and re.search(r'\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}|'
                            r'\d{1,2}(?:st|nd|rd|th)|'
                            r'jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|'
                            r'jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|'
                            r'oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|'
                            r'mon(?:day)?|tues(?:day)?|wed(?:nesday)?|'
                            r'thurs(?:day)?|fri(?:day)?|satur(?:day)?|sun(?:day)?)\b',
                            body, re.IGNORECASE)):
            relevant.append(body)
    relevant = relevant[-4:]
    return ('\n\n'.join(f'Message {index}: {body}' for index, body in enumerate(relevant, 1))
            if len(relevant) > 1 else (relevant[0] if relevant else ''))


def _preferred_interview_duration(conversation, instruction='',
                                  suggested_duration=None, fallback=30):
    """Use an explicit request, then the latest faculty message about length."""
    requested = calendar_agent.interview_minutes_in_text(instruction)
    if requested:
        return requested
    if str(suggested_duration) in ('15', '30', '45', '60'):
        return int(suggested_duration)
    from_messages = calendar_agent.faculty_interview_minutes(conversation)
    if from_messages:
        return from_messages
    return int(fallback) if str(fallback) in ('15', '30', '45', '60') else 30


@app.route('/messages')
@role_required('student', 'faculty')
def messages_inbox():
    pending = calendar_store.pending_cancellations_for_user(current_user.net_id)
    for item in pending:
        item['job'] = (background_jobs.status(f'calendar_reschedule:{item["offer_id"]}')
                       or background_jobs.status(f'calendar_cancel:{item["offer_id"]}'))
    return render_template('messages_inbox.html',
                           conversations=get_message_inbox(current_user.net_id),
                           calendar_health=calendar_store.connection_health(current_user.net_id),
                           pending_cancellations=pending)


@app.route('/messages/<int:application_id>', methods=['GET', 'POST'])
@role_required('student', 'faculty')
def application_messages(application_id):
    conversation = get_application_conversation(application_id, current_user.net_id)
    if conversation is None:
        return 'Conversation not found', 404
    if request.method == 'POST':
        if not _valid_message_csrf():
            return 'Invalid form token', 400
        if conversation['status'] in ('accepted', 'rejected'):
            flash('This application has a final decision, so the conversation is closed.', 'warning')
            return redirect(url_for('application_messages', application_id=application_id))
        try:
            message_id = create_application_message(
                application_id, current_user.net_id, request.form.get('body', '')
            )
        except ValueError as error:
            flash(str(error), 'danger')
            return redirect(url_for('application_messages', application_id=application_id))
        if message_id is False:
            flash('This application has a final decision, so the conversation is closed.', 'warning')
        elif message_id is None:
            return 'Conversation not found', 404
        elif current_user.net_id == conversation['student_net_id']:
            flash('Message sent to the faculty inbox.', 'success')
        else:
            flash('Message sent to the student inbox.', 'success')
        return redirect(url_for('application_messages', application_id=application_id))
    return _render_application_messages(conversation)


@app.post('/messages/<int:application_id>/assistant/suggest')
@role_required('student', 'faculty')
def suggest_message_reply(application_id):
    if not _valid_message_csrf():
        return jsonify(error='Refresh the conversation and try again.'), 400
    conversation = get_application_conversation(application_id, current_user.net_id)
    if conversation is None:
        return jsonify(error='Conversation not found.'), 404
    if conversation['status'] in ('accepted', 'rejected'):
        return jsonify(error='This conversation is closed.'), 409

    instruction = request.form.get('instruction', '').strip()
    draft = request.form.get('draft', '').strip()
    if not instruction or len(instruction) > 500 or len(draft) > 5000:
        return jsonify(error='Use up to 500 characters for your request and 5000 for the draft.'), 400

    offers = calendar_store.offers_for_application(application_id, current_user.net_id)
    state = calendar_store.scheduling_state(offers)
    context = {
        'role': current_user.role,
        'recipient_role': 'faculty' if current_user.role == 'student' else 'student',
        'user_name': (conversation['student_name'] if current_user.role == 'student'
                      else conversation['faculty_name']),
        'recipient_name': (conversation['faculty_name'] if current_user.role == 'student'
                           else conversation['student_name']),
        'fellowship': conversation['fellowship_name'],
        'application_status': conversation['status'], 'interview_status': state,
        'thread': [{'from': 'me' if m['sender_net_id'] == current_user.net_id else 'other participant',
                    'text': m['body'][:1200]} for m in conversation['messages'][-8:]],
        'current_draft': draft, 'instruction': instruction,
    }
    key = _ai_cache_key('message_reply_v4', b'', {
        'user': current_user.net_id, 'application': application_id, 'context': context})
    result = get_cached_ai_result(key)
    if result is None:
        if not os.environ.get('GEMINI_API_KEY'):
            return jsonify(error='AI drafting is unavailable. You can still write your reply below.'), 503
        allowed, retry = consume_ai_rate_limit(current_user.net_id, 'message_reply',
                                              *AI_RATE_LIMITS['message_reply'])
        if not allowed:
            return jsonify(error=f'Draft limit reached. Try again in {(retry + 59) // 60} minutes.'), 429
        try:
            result = message_assistant.suggest_reply(context)
        except Exception as exc:
            app.logger.warning('Message drafting failed (%s)', type(exc).__name__)
            return jsonify(error='Could not generate a draft. Try again or write your own reply.'), 503
        cache_ai_result(key, 'message_reply', current_user.net_id, result)
    target = ('interview-offers' if state != 'ready' else
              'schedule-interview' if current_user.role == 'faculty' else 'guided-scheduling')
    return jsonify(**result, scheduling_target=target)


def _sync_calendar_meeting(conversation, offers):
    """Reconcile one booked event with Google without trusting stale local state."""
    meeting = next((offer for offer in offers or []
                    if offer['status'] in ('booked', 'cancel_pending')), None)
    if not meeting:
        return None
    try:
        encrypted = calendar_store.get_connection(conversation['faculty_net_id'])
        if not encrypted:
            raise calendar_agent.CalendarError('Faculty must reconnect Google Calendar to check this meeting.')
        token = calendar_agent.access_token(encrypted, timeout=6)
        event = calendar_agent.get_event(token, meeting['calendar_event_id'])
        if event and event.get('status') != 'cancelled':
            slot = meeting['slots'][meeting['selected_index']]
            if not calendar_agent.event_matches(event, conversation['student_email'], slot):
                raise calendar_agent.CalendarError('This calendar event changed. Faculty must review it before cancellation.')
            if (meeting['status'] == 'booked'
                    and not calendar_agent.student_declined_event(event, conversation['student_email'])):
                return None
            actor = (conversation['student_net_id'] if meeting['status'] == 'booked'
                     else meeting['cancel_requested_by'] or conversation['faculty_net_id'])
            calendar_store.begin_cancellation(conversation['application_id'], meeting['offer_id'], actor)
            calendar_agent.delete_event(token, meeting['calendar_event_id'])
        else:
            # A missing organizer event means a faculty-side Google cancellation.
            if meeting['status'] == 'booked':
                calendar_store.begin_cancellation(
                    conversation['application_id'], meeting['offer_id'],
                    conversation['faculty_net_id'])
        calendar_store.finish_cancellation(
            conversation['application_id'], meeting['offer_id'],
            conversation['faculty_net_id'])
    except calendar_agent.CalendarError as error:
        return str(error)
    return None


def _queue_calendar_proposal(application_id, user_net_id):
    conversation = get_application_conversation(application_id, user_net_id)
    if not conversation:
        return 'Conversation not found.'
    if not calendar_store.assistant_request(application_id, user_net_id):
        return 'No scheduling request is ready.'
    if (calendar_store.connection_health(conversation['student_net_id']) or {}).get('status') == 'reconnect_required':
        return 'Waiting for the student to reconnect Google Calendar.'
    if (calendar_store.connection_health(conversation['faculty_net_id']) or {}).get('status') == 'reconnect_required':
        return 'Faculty must reconnect Google Calendar first.'
    if not calendar_store.get_connection(conversation['student_net_id']):
        return 'Waiting for the student to connect Google Calendar.'
    if not calendar_store.get_connection(conversation['faculty_net_id']):
        return 'Faculty must connect Google Calendar first.'
    background_jobs.enqueue(f'calendar_propose:{application_id}:{uuid.uuid4().hex}',
                            'calendar_propose',
                            {'application_id': application_id, 'user_net_id': user_net_id})
    return None


@app.route('/messages/<int:application_id>/interviews/<offer_id>/cancel', methods=['POST'])
@role_required('student', 'faculty')
def cancel_interview(application_id, offer_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    claim = calendar_store.begin_cancellation(application_id, offer_id, current_user.net_id)
    if claim is None:
        return 'Interview not found', 404
    if claim is False:
        flash('This interview is no longer booked.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    conversation = get_application_conversation(application_id, current_user.net_id)
    offers = calendar_store.offers_for_application(application_id, current_user.net_id)
    key = f'calendar_cancel:{offer_id}'
    if not background_jobs.retry(key):
        background_jobs.enqueue(key, 'calendar_cancel',
                                {'application_id': application_id, 'offer_id': offer_id,
                                 'faculty_net_id': conversation['faculty_net_id']})
    flash('Interview cancellation queued. Check this conversation for its status.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/interviews/refresh', methods=['POST'])
@role_required('student', 'faculty')
def refresh_interview_calendar(application_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    conversation = get_application_conversation(application_id, current_user.net_id)
    if conversation is None:
        return 'Conversation not found', 404
    offers = calendar_store.offers_for_application(application_id, current_user.net_id)
    background_jobs.enqueue(f'calendar_reconcile:{application_id}:{uuid.uuid4().hex}',
                            'calendar_reconcile',
                            {'application_id': application_id,
                             'faculty_net_id': conversation['faculty_net_id']})
    flash('Calendar status check queued.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


def _render_application_messages(conversation, preview=None, calendar_form=None,
                                 calendar_error=None):
    preview_status = None
    preview_send_job = None
    if preview is None and current_user.role == 'faculty':
        stored_preview = calendar_store.get_preview(conversation['application_id'],
                                                    current_user.net_id)
        if (stored_preview and datetime.now(timezone.utc).timestamp()
                - stored_preview['created_at_epoch'] <= 900):
            preview_status = stored_preview['status']
            calendar_form = calendar_form or stored_preview['form']
            if preview_status == 'ready':
                preview = stored_preview['result']
                preview_send_job = background_jobs.status(
                    f'calendar_send_offer:{stored_preview["generation"]}')
            elif preview_status == 'failed':
                calendar_error = stored_preview['error_text']
    offers = calendar_store.offers_for_application(
        conversation['application_id'], current_user.net_id)
    scheduling_state = calendar_store.scheduling_state(offers)
    if scheduling_state != 'ready' and current_user.role == 'faculty':
        preview = None
        preview_status = None
    encrypted = calendar_store.get_connection(current_user.net_id)
    connected = bool(encrypted and calendar_agent.connection_readable(encrypted))
    student_encrypted = calendar_store.get_connection(conversation['student_net_id'])
    student_connected = bool(student_encrypted and
                             calendar_agent.connection_readable(student_encrypted))
    assistant_request = calendar_store.assistant_request(
        conversation['application_id'], current_user.net_id)
    pending_offer = next((o for o in offers or [] if o['status'] == 'cancel_pending'), None)
    cancellation_job = None
    if pending_offer:
        cancellation_job = (
            background_jobs.status(f'calendar_reschedule:{pending_offer["offer_id"]}')
            or background_jobs.status(f'calendar_cancel:{pending_offer["offer_id"]}'))
    booking_jobs = {o['offer_id']: background_jobs.status(f'calendar_book:{o["offer_id"]}')
                    for o in offers or [] if o['status'] in ('booking', 'offered')}
    return render_template('application_messages.html', conversation=conversation,
                           csrf_token=_message_csrf_token(), interview_offers=offers,
                           calendar_connected=connected,
                           calendar_health=calendar_store.connection_health(current_user.net_id),
                           cancellation_job=cancellation_job,
                           booking_jobs=booking_jobs,
                           student_calendar_connected=student_connected,
                           assistant_request=assistant_request,
                           calendar_reconnect_required=bool(encrypted and not connected),
                           calendar_configured=calendar_agent.configured(),
                           calendar_preview=preview,
                           calendar_preview_status=preview_status,
                           calendar_preview_send_job=preview_send_job,
                           calendar_scheduling_state=scheduling_state,
                           student_availability_note=(
                               _latest_student_availability_note(conversation)
                               if scheduling_state == 'ready' else ''),
                           calendar_form=calendar_form or {},
                           interview_duration=_preferred_interview_duration(
                               conversation, (calendar_form or {}).get('instruction', ''),
                               (calendar_form or {}).get('assistant_duration'),
                               fallback=(assistant_request['plan']['duration']
                                         if assistant_request else 30)),
                           calendar_error=calendar_error,
                           calendar_ai_available=bool(os.environ.get('GEMINI_API_KEY')),
                           calendar_now=datetime.now(timezone.utc).isoformat(),
                           calendar_now_epoch=int(datetime.now(timezone.utc).timestamp()),
                           format_calendar_slot=calendar_agent.format_slot,
                           format_calendar_expiry=calendar_agent.format_expiry)


@app.route('/calendar/connect')
@role_required('student', 'faculty')
def calendar_connect():
    if not calendar_agent.configured():
        flash('Google Calendar is not configured for this Docker deployment.', 'warning')
        return redirect(url_for('messages_inbox'))
    state = secrets.token_urlsafe(32)
    session['calendar_oauth_state'] = state
    session['calendar_oauth_user'] = current_user.net_id
    session['calendar_oauth_role'] = current_user.role
    application_id = request.args.get('application_id', type=int)
    if application_id and not get_application_conversation(application_id, current_user.net_id):
        return 'Conversation not found', 404
    session['calendar_oauth_application'] = application_id
    redirect_uri = os.environ['GOOGLE_OAUTH_REDIRECT_URI']
    session['calendar_oauth_redirect_uri'] = redirect_uri
    return redirect(calendar_agent.AUTH_URL + '?' + urlencode({
        'client_id': os.environ['GOOGLE_CLIENT_ID'],
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': ' '.join(calendar_agent.STUDENT_SCOPES if current_user.role == 'student'
                          else calendar_agent.SCOPES),
        'state': state,
        'access_type': 'offline',
        'prompt': 'consent',
    }))


@app.route('/calendar/callback')
@role_required('student', 'faculty')
def calendar_callback():
    expected = session.pop('calendar_oauth_state', None)
    redirect_uri = session.pop('calendar_oauth_redirect_uri', None)
    user_net_id = session.pop('calendar_oauth_user', None)
    role = session.pop('calendar_oauth_role', None)
    application_id = session.pop('calendar_oauth_application', None)
    destination = (url_for('application_messages', application_id=application_id)
                   if application_id else url_for('messages_inbox'))
    if (not expected or user_net_id != current_user.net_id or role != current_user.role
            or not hmac.compare_digest(request.args.get('state', ''), expected)):
        return 'Invalid calendar authorization state', 400
    if not request.args.get('code') or not redirect_uri:
        flash('Google Calendar connection was cancelled.', 'warning')
        return redirect(destination)
    try:
        ciphertext = calendar_agent.exchange_code(request.args['code'], redirect_uri)
        calendar_store.save_connection(current_user.net_id, ciphertext, current_user.role)
    except calendar_agent.CalendarError as error:
        flash(str(error), 'danger')
    else:
        flash('Google Calendar connected. Only Busy time is used to find shared slots.', 'success')
        if application_id:
            error = _queue_calendar_proposal(application_id, current_user.net_id)
            if error and not error.startswith('No scheduling request'):
                flash(error, 'warning')
    return redirect(destination)


@app.route('/calendar/disconnect', methods=['POST'])
@role_required('student', 'faculty')
def calendar_disconnect():
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    calendar_store.disconnect(current_user.net_id)
    flash('Google Calendar disconnected. Existing calendar events remain in place.', 'success')
    application_id = request.form.get('application_id', type=int)
    if application_id and get_application_conversation(application_id, current_user.net_id):
        return redirect(url_for('application_messages', application_id=application_id))
    return redirect(url_for('messages_inbox'))


@app.route('/messages/<int:application_id>/assistant/setup', methods=['POST'])
@role_required('faculty')
def setup_interview_assistant(application_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    conversation = get_application_conversation(application_id, current_user.net_id)
    if not conversation or conversation['faculty_net_id'] != current_user.net_id:
        return 'Conversation not found', 404
    if not calendar_store.get_connection(current_user.net_id):
        flash('Connect Google Calendar before enabling the assistant.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    try:
        previous = calendar_store.assistant_request(application_id, current_user.net_id)
        duration = _preferred_interview_duration(
            conversation, suggested_duration=request.form.get('assistant_duration'),
            fallback=previous['plan']['duration'] if previous else 30)
        plan = calendar_assistant.validate_plan({**request.form, 'duration': duration})
        plan['duration_context_message_id'] = max(
            (message['message_id'] for message in conversation['messages']
             if message['sender_net_id'] == conversation['faculty_net_id']), default=0)
    except calendar_agent.CalendarError as error:
        flash(str(error), 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    result = calendar_store.save_assistant_request(application_id, current_user.net_id, plan)
    if result is None:
        return 'Conversation not found', 404
    if result is False:
        flash('A current interview or closed application prevents a new proposal.', 'warning')
    else:
        error = _queue_calendar_proposal(application_id, current_user.net_id)
        flash(error or 'Assistant is finding shared interview times.',
              'warning' if error and 'Waiting for the student' not in error else 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/assistant/continue', methods=['POST'])
@role_required('student', 'faculty')
def continue_interview_assistant(application_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    request_state = calendar_store.assistant_request(application_id, current_user.net_id)
    if request_state is None:
        return 'Scheduling request not found', 404
    offers = calendar_store.offers_for_application(application_id, current_user.net_id)
    if calendar_store.scheduling_state(offers) != 'ready':
        flash('An offer or interview is already active. Use its controls below.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    if request_state['status'] == 'offered':
        calendar_store.save_assistant_request(
            application_id, current_user.net_id, request_state['plan'])
    error = _queue_calendar_proposal(application_id, current_user.net_id)
    flash(error or 'Assistant is finding shared interview times.',
          'warning' if error and 'Waiting for the student' not in error else 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/interviews/<offer_id>/reschedule', methods=['POST'])
@role_required('student', 'faculty')
def reschedule_interview(application_id, offer_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    conversation = get_application_conversation(application_id, current_user.net_id)
    if conversation is None:
        return 'Conversation not found', 404
    claim = calendar_store.begin_cancellation(application_id, offer_id, current_user.net_id)
    if claim is None:
        return 'Interview not found', 404
    if claim is False:
        flash('This interview is no longer booked.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    current_request = calendar_store.assistant_request(application_id, current_user.net_id)
    offers = calendar_store.offers_for_application(application_id, current_user.net_id)
    plan = (current_request['plan'] if current_request else {
        'duration': int((datetime.fromisoformat(claim['slot']['end'])
                         - datetime.fromisoformat(claim['slot']['start'])).total_seconds() // 60),
        'slot_count': 3, 'days_ahead': 7,
        'zone_name': next((offer['zone_name'] for offer in offers
                           if offer['offer_id'] == offer_id), 'America/New_York'),
    })
    background_jobs.enqueue(f'calendar_reschedule:{offer_id}', 'calendar_reschedule',
                            {'application_id': application_id,
                             'faculty_net_id': conversation['faculty_net_id'],
                             'plan': plan})
    flash('Rescheduling queued. New times will appear in Messages.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/interviews/preview', methods=['POST'])
@role_required('faculty')
def preview_interview_offer(application_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    if not calendar_agent.configured():
        return 'Google Calendar is not configured', 503
    conversation = get_application_conversation(application_id, current_user.net_id)
    if not conversation or conversation['faculty_net_id'] != current_user.net_id:
        return 'Conversation not found', 404
    if conversation['status'] in ('accepted', 'rejected'):
        return 'Conversation closed', 409
    if calendar_store.scheduling_state(
            calendar_store.offers_for_application(application_id, current_user.net_id)) != 'ready':
        flash('Wait for the student to respond to the current offer, or review the booked interview.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    encrypted = calendar_store.get_connection(current_user.net_id)
    if not encrypted:
        flash('Connect Google Calendar first.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    form = {key: request.form.get(key, '') for key in (
        'start_date', 'end_date', 'slot_count', 'zone_name',
        'instruction', 'analyze_student_note', 'assistant_duration')}
    form['instruction'] = form['instruction'][:500]
    form['duration'] = str(_preferred_interview_duration(
        conversation, form['instruction'], form['assistant_duration']))
    generation = calendar_store.request_preview(application_id, current_user.net_id, form)
    if not generation:
        flash('An interview offer is already active.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    background_jobs.enqueue(f'calendar_preview:{generation}', 'calendar_preview',
                            {'application_id': application_id,
                             'faculty_net_id': current_user.net_id,
                             'generation': generation})
    flash('Finding available interview times. This page will update shortly.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


def build_interview_preview(application_id, faculty_net_id, form):
    """Build a faculty-only draft in the worker, with fresh Google availability."""
    conversation = get_application_conversation(application_id, faculty_net_id)
    if not conversation or conversation['faculty_net_id'] != faculty_net_id:
        raise calendar_agent.CalendarError('Conversation not found.')
    if conversation['status'] in ('accepted', 'rejected'):
        raise calendar_agent.CalendarError('This application is closed.')
    if calendar_store.scheduling_state(
            calendar_store.offers_for_application(application_id, faculty_net_id)) != 'ready':
        raise calendar_agent.CalendarError('Another interview offer is already active.')
    start_date = form.get('start_date', '')
    end_date = form.get('end_date', '')
    duration = _preferred_interview_duration(
        conversation, form.get('instruction', ''), form.get('assistant_duration'),
        fallback=form.get('duration') or 30)
    slot_count = form.get('slot_count') or '3'
    zone_name = form.get('zone_name') or 'America/New_York'
    instruction = (form.get('instruction') or '')[:500]
    note = _latest_student_availability_note(conversation)
    mentions_student_availability = bool(re.search(
        r'\bstudent(?:.s)? (?:provided |stated |suggested )?'
        r'(?:availability|message|reply|times)\b',
        instruction, re.IGNORECASE))
    analyze_student_note = (form.get('analyze_student_note') == '1'
                            or (bool(note) and bool(instruction)
                                and not start_date and not end_date)
                            or (mentions_student_availability and bool(note)))
    try:
        if zone_name not in calendar_agent.SCHEDULING_ZONES:
            raise calendar_agent.CalendarError('Choose a supported US time zone for interviews.')
        slot_count = calendar_agent.validate_slot_count(slot_count)
        use_ai = False
        plan_cache_key = None
        availability_windows = None
        if mentions_student_availability and not note:
            raise calendar_agent.CalendarError(
                'No student availability is in recent messages. Ask the student for times '
                'or have them connect Google Calendar, then try again.')
        if not analyze_student_note and bool(start_date) != bool(end_date):
            raise calendar_agent.CalendarError('Set both dates, or leave both blank to search the next seven days.')
        if analyze_student_note:
            if not note:
                raise calendar_agent.CalendarError('No student availability message is ready to analyze.')
            if not os.environ.get('GEMINI_API_KEY'):
                raise calendar_agent.CalendarError('AI availability analysis is unavailable.')
            local_today = datetime.now(ZoneInfo(zone_name)).date().isoformat()
            plan_cache_key = _calendar_cache_key('calendar_student_availability', {
                'faculty_net_id': faculty_net_id, 'application_id': application_id,
                'note': note, 'zone_name': zone_name, 'local_today': local_today,
            })
            cached_plan = get_cached_ai_result(plan_cache_key)
            if cached_plan is not None:
                analyzed_zone = cached_plan['zone_name']
                availability_windows = cached_plan['windows']
            else:
                use_ai, retry_after = consume_ai_rate_limit(
                    faculty_net_id, 'calendar_offer_draft',
                    *AI_RATE_LIMITS['calendar_offer_draft'])
                if not use_ai:
                    minutes = max(1, (retry_after + 59) // 60)
                    raise calendar_agent.CalendarError(
                        f'AI scheduling limit reached. Try again in about {minutes} minutes.')
                analyzed_zone, availability_windows = calendar_agent.analyze_student_availability(
                    note, zone_name)
                cache_ai_result(plan_cache_key, 'calendar_student_availability',
                                faculty_net_id, {
                                    'zone_name': analyzed_zone,
                                    'windows': availability_windows,
                                })
            zone_name = analyzed_zone
            availability_windows = calendar_agent.validate_student_windows(
                availability_windows, zone_name)
            count_match = re.search(r'\b(\d+)\s+(?:interview\s+)?'
                                    r'(?:slots?|times?|options?)\b', instruction, re.IGNORECASE)
            if count_match:
                slot_count = calendar_agent.validate_slot_count(count_match.group(1))
            local_today = datetime.now(ZoneInfo(zone_name)).date()
            requested_start = calendar_agent.requested_start_date(instruction, local_today)
            requested_end = (local_today + timedelta(days=7)
                             if re.search(r'\bnext week\b', instruction, re.IGNORECASE)
                             else None)
            availability_windows = [window for window in availability_windows
                                    if (not requested_start or window['date'] >= requested_start.isoformat())
                                    and (not requested_end or window['date'] <= requested_end.isoformat())]
            if not availability_windows:
                raise calendar_agent.CalendarError(
                    'No student availability matches the requested date range.')
            start_date = min(window['date'] for window in availability_windows)
            end_date = max(window['date'] for window in availability_windows)
            use_ai = False  # The time analysis is AI-assisted; the offer text is a template.
        elif instruction and not start_date and not end_date:
            if not os.environ.get('GEMINI_API_KEY'):
                raise calendar_agent.CalendarError('AI scheduling is unavailable. Choose exact dates instead.')
            try:
                local_today = datetime.now(ZoneInfo(zone_name)).date().isoformat()
            except ZoneInfoNotFoundError as exc:
                raise calendar_agent.CalendarError('Choose a valid time zone.') from exc
            plan_cache_key = _calendar_cache_key('calendar_plan', {
                'faculty_net_id': faculty_net_id,
                'instruction': instruction,
                'zone_name': zone_name,
                'default_duration': duration,
                'default_slot_count': slot_count,
                'local_today': local_today,
            })
            cached_plan = get_cached_ai_result(plan_cache_key)
            if cached_plan is not None:
                start_date = cached_plan['start_date']
                end_date = cached_plan['end_date']
                duration = cached_plan['duration']
                slot_count = cached_plan['slot_count']
            else:
                use_ai, retry_after = consume_ai_rate_limit(
                    faculty_net_id, 'calendar_offer_draft',
                    *AI_RATE_LIMITS['calendar_offer_draft'])
                if not use_ai:
                    minutes = max(1, (retry_after + 59) // 60)
                    raise calendar_agent.CalendarError(
                        f'AI scheduling limit reached. Try again in about {minutes} minutes, '
                        'or choose exact dates below.')
                start_date, end_date, duration, slot_count = calendar_agent.interpret_request(
                    instruction, zone_name, duration, slot_count)
                duration = _preferred_interview_duration(
                    conversation, instruction, form.get('assistant_duration'), fallback=duration)
                cache_ai_result(plan_cache_key, 'calendar_plan', faculty_net_id, {
                    'start_date': start_date, 'end_date': end_date, 'duration': duration,
                    'slot_count': slot_count,
                })
            duration = _preferred_interview_duration(
                conversation, instruction, form.get('assistant_duration'), fallback=duration)
        elif not start_date and not end_date:
            try:
                first = datetime.now(ZoneInfo(zone_name)).date() + timedelta(days=1)
            except ZoneInfoNotFoundError as exc:
                raise calendar_agent.CalendarError('Choose a valid time zone.') from exc
            start_date = first.isoformat()
            end_date = (first + timedelta(days=6)).isoformat()
        excluded_dates = calendar_agent.excluded_days_in_request(
            instruction, start_date, end_date)
        # Validate the window before making an external request.
        if availability_windows is not None:
            if not calendar_agent.slots_for_student_windows(
                    availability_windows, duration, zone_name, [], slot_count=slot_count,
                    excluded_dates=excluded_dates):
                raise calendar_agent.CalendarError(
                    'No interview times match the student’s stated hours. Try a shorter interview or ask the student for more availability.')
        else:
            calendar_agent.slots_for_window(start_date, end_date, duration, zone_name, [],
                                            slot_count=slot_count, excluded_dates=excluded_dates)
        zone = ZoneInfo(zone_name)
        begin = datetime.combine(date.fromisoformat(start_date), time.min, zone).astimezone(timezone.utc)
        end = datetime.combine(date.fromisoformat(end_date) + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
        busy = calendar_assistant.shared_busy(
            faculty_net_id, conversation['student_net_id'], begin, end)
        busy.extend(calendar_agent.unavailable_intervals_in_request(
            instruction, start_date, end_date, zone_name))
        if availability_windows is not None:
            slots = calendar_agent.slots_for_student_windows(
                availability_windows, duration, zone_name, busy, slot_count=slot_count,
                excluded_dates=excluded_dates)
        else:
            slots = calendar_agent.slots_for_window(
                start_date, end_date, duration, zone_name, busy, slot_count=slot_count,
                excluded_dates=excluded_dates)
        if not slots:
            raise calendar_agent.CalendarError(
                'No shared free time matches the student’s availability. Try a shorter interview or ask the student for more times.'
                if availability_windows is not None else
                'No available interview times in that window. Try a wider date range or a shorter interview.')
        draft_cache_key = None
        if plan_cache_key and availability_windows is None:
            draft_cache_key = _calendar_cache_key('calendar_message', {
                'faculty_net_id': faculty_net_id,
                'application_id': application_id,
                'fellowship_name': conversation['fellowship_name'],
                'instruction': instruction,
                'zone_name': zone_name,
                'duration': duration,
                'slot_count': slot_count,
                'slots': slots,
            })
        cached_draft = get_cached_ai_result(draft_cache_key) if draft_cache_key else None
        if availability_windows is not None:
            draft = calendar_agent.draft_revised_offer(
                conversation['student_name'], slots, zone_name, duration)
        elif cached_draft is not None:
            draft = cached_draft['draft']
        else:
            draft = calendar_agent.draft_offer(conversation['fellowship_name'], slots,
                                               zone_name, duration, instruction, use_ai=use_ai)
            if draft_cache_key and use_ai:
                cache_ai_result(draft_cache_key, 'calendar_message', faculty_net_id,
                                {'draft': draft})
    except calendar_agent.CalendarError:
        raise
    return {'application_id': application_id,
                                    'faculty_net_id': faculty_net_id,
                                    'slots': slots, 'zone_name': zone_name,
                                    'outside_standard_hours_count': (
                                        sum(not calendar_agent.standard_interview_hours(
                                            datetime.fromisoformat(slot['start']),
                                            datetime.fromisoformat(slot['end']), zone_name)
                                            for slot in slots)
                                        if availability_windows is not None else 0),
                                    'created_at': datetime.now(timezone.utc).timestamp(),
                                    'start_date': start_date, 'end_date': end_date,
                                    'duration': duration, 'slot_count': slot_count,
                                    'availability_windows': availability_windows,
                                    'availability_sources': (
                                        'student messages and both Google Calendars'
                                        if availability_windows is not None and
                                        calendar_store.get_connection(conversation['student_net_id'])
                                        else 'student messages and faculty Google Calendar'
                                        if availability_windows is not None else
                                        'both Google Calendars'
                                        if calendar_store.get_connection(conversation['student_net_id'])
                                        else 'faculty Google Calendar only'),
                                    'draft': draft}


@app.route('/messages/<int:application_id>/interviews/send', methods=['POST'])
@role_required('faculty')
def send_interview_offer(application_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    conversation = get_application_conversation(application_id, current_user.net_id)
    if not conversation or conversation['faculty_net_id'] != current_user.net_id:
        return 'Conversation not found', 404
    stored_preview = calendar_store.get_preview(application_id, current_user.net_id)
    preview = (stored_preview['result'] if stored_preview
               and stored_preview['status'] == 'ready' else None)
    if (not preview or preview['application_id'] != application_id
            or preview['faculty_net_id'] != current_user.net_id
            or datetime.now(timezone.utc).timestamp() - preview['created_at'] > 900):
        return 'Interview preview expired; generate it again', 400
    if preview['zone_name'] not in calendar_agent.SCHEDULING_ZONES:
        flash('Choose a supported US time zone and find new interview times.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    if calendar_store.scheduling_state(
            calendar_store.offers_for_application(application_id, current_user.net_id)) != 'ready':
        flash('Another interview offer is already open or an interview has been booked.', 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    body = request.form.get('body', '').strip()
    if not body or len(body) > 5000:
        return 'Offer message must contain 1 to 5000 characters', 400
    if not stored_preview or stored_preview['status'] != 'ready':
        return 'Interview preview expired; generate it again', 400
    key = f'calendar_send_offer:{stored_preview["generation"]}'
    if not background_jobs.retry(key):
        background_jobs.enqueue(key, 'calendar_send_offer',
                                {'application_id': application_id,
                                 'faculty_net_id': current_user.net_id,
                                 'generation': stored_preview['generation'],
                                 'body': body})
    flash('Interview offer queued. It will appear in Messages after a final availability check.',
          'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/interviews/<offer_id>/decline', methods=['POST'])
@role_required('student')
def decline_interview_offer(application_id, offer_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    try:
        result = calendar_store.decline_offer(
            application_id, offer_id, current_user.net_id, request.form.get('reason', ''))
    except ValueError as error:
        flash(str(error), 'warning')
        return redirect(url_for('application_messages', application_id=application_id))
    if result is None:
        return 'Interview offer not found', 404
    if result is False:
        flash('These interview times can no longer be declined.', 'warning')
    else:
        flash('Faculty was notified in Messages. They can propose new times.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/interviews/<offer_id>/book', methods=['POST'])
@role_required('student')
def book_interview_slot(application_id, offer_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    try:
        slot_index = int(request.form.get('slot_index', '-1'))
    except ValueError:
        return 'Invalid interview slot', 400
    claim = calendar_store.claim_slot(application_id, offer_id,
                                     current_user.net_id, slot_index)
    if claim is None:
        return 'Interview offer not found or already booked', 404
    if claim is False:
        return 'Conversation closed', 409
    key = f'calendar_book:{offer_id}'
    if not background_jobs.retry(key):
        background_jobs.enqueue(key, 'calendar_book',
                                {'application_id': application_id, 'offer_id': offer_id})
    flash('Booking queued. Confirmation will appear in Messages.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/<int:message_id>/retry-email', methods=['POST'])
@role_required('student', 'faculty')
def retry_message_email(application_id, message_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    if not queue_message_email_retry(application_id, message_id, current_user.net_id):
        return 'Message not found', 404
    flash('Email copy queued for another attempt.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/messages/<int:application_id>/<int:message_id>/delete', methods=['POST'])
@role_required('student', 'faculty')
def delete_message(application_id, message_id):
    if not _valid_message_csrf():
        return 'Invalid form token', 400
    if not delete_application_message(application_id, message_id, current_user.net_id):
        return 'Message not found', 404
    flash('Message deleted from the conversation.', 'success')
    return redirect(url_for('application_messages', application_id=application_id))


@app.route('/applications', methods=['GET'])
@role_required('student')
def applications():
    student_net_id = current_user.net_id
    apps = get_student_applications(student_net_id)
    return render_template('applications.html', applications_list=apps)

@app.route('/student')
def student():
    analytics_client.log_event("student_signup_click", "signup_box_test", g.visitor_id)
    return render_template('register.html', role="Student")

@app.route('/lab_member')
def lab_member():
    analytics_client.log_event("lab_member_signup_click", "signup_box_test", g.visitor_id)
    return render_template('register.html', role="Faculty")

@app.route('/add_fellowship', methods=['GET', 'POST'])
@role_required('faculty')
def add_fellowship():
    if request.method == 'POST':
        fellow_name = request.form.get('fellow_name')
        description = request.form.get('description')
        deadline = request.form.get('deadline')
        stipend = request.form.get('stipend')
        class_years = request.form.getlist('class_year[]')
        standing_ranks = {
            'Freshman': 1,
            'Sophomore': 2,
            'Junior': 3,
            'Senior': 4,
            'Masters': 5,
        }
        allowed_standings = set(standing_ranks)
        class_years = [year for year in class_years if year in allowed_standings]
        if not class_years:
            flash("Select a minimum eligible standing.", "warning")
            return redirect(url_for('add_fellowship'))
        minimum_standing_rank = min(
            (standing_ranks[year] for year in class_years),
            default=1
        )
        years = ",".join(class_years)
        with connect('labsatyale.sqlite', isolation_level=None, uri=True) as conn:
            with closing(conn.cursor()) as cursor:
                query = '''SELECT l.lab_num , l.lab_name,
                 (u.first_name || ' ' || u.last_name) AS faculty_name
                    FROM labs l
                        JOIN faculty f
                            ON l.faculty_net_id=f.net_id
                        JOIN Users u
                            ON f.net_id=u.net_id
                        WHERE u.net_id = ?
                        '''
                cursor.execute(query, (current_user.net_id,))
                result = cursor.fetchall()
                lab_num, lab_name, faculty_name = result[0]

                cursor.execute('''
                 INSERT INTO fellowships (
                     lab_num, name, class_years, minimum_standing_rank,
                     description, deadline, stipend
                 ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (
                    lab_num, fellow_name, years, minimum_standing_rank,
                    description, deadline, stipend
                ))

                conn.commit()
                background_jobs.enqueue(f'fellowship_email:{uuid.uuid4().hex}',
                                        'fellowship_email',
                                        {'fellowship_name': fellow_name,
                                         'class_years': class_years})
                return redirect(url_for('fellowships'))

    fellowship_id = _get_faculty_fellowship_id()
    return render_template('add_fellowships.html', fellowship_id=fellowship_id)


@app.route('/register', methods=['POST'])
def register():
    first_name = request.form['first_name']
    last_name = request.form['last_name']
    net_id = request.form['net_id']
    email = request.form['email']
    role = request.form['role']
    password = request.form['password']
    if role == "Student":
        major = request.form['major']
        class_year = request.form['class_year']
        standing_by_year = {
            '2029': 'Freshman',
            '2028': 'Sophomore',
            '2027': 'Junior',
            '2026': 'Senior',
            'Masters': 'Masters',
        }
        academic_standing = standing_by_year.get(class_year)
        stored_class_year = class_year if class_year.isdigit() else None
        if get_user_by_netid([net_id]):
            return render_template('register.html', role="Student", msg="User already exists")
        elif get_user_by_email([email]):
            return render_template('register.html', role="Student", msg="Email already exists")
        else:
            ## Add the user to the database and redirect to profile
            with connect('labsatyale.sqlite', isolation_level=None, uri=True) as conn:
                with closing(conn.cursor()) as cursor:
                    cursor.execute('''
                        INSERT INTO users (net_id, first_name, last_name, email, password_hash, role)
                        VALUES (?, ?, ?, ?, ?, ?)
                    ''',(net_id, first_name, last_name, email, generate_password_hash(password), role.lower()))
                    cursor.execute('''
                        INSERT INTO students (net_id, class_year, academic_standing, major)
                        VALUES (?, ?, ?, ?)
                    ''',(net_id, stored_class_year, academic_standing, major))
                    conn.commit()
            background_jobs.enqueue(f'signup_email:{net_id}', 'signup_email',
                                    {'email': email, 'first_name': first_name})
            return redirect(url_for('profile'))
    elif role == "Faculty":
        discipline = request.form['discipline']
        lab_name = request.form['lab_name']
        lab_description = request.form['lab_description']
        lab_website = request.form['lab_website']
        lab_location = request.form['location']
        if get_user_by_netid([net_id]):
            return render_template('register.html', role="Faculty", msg="User already exists")
        elif get_user_by_email([email]):
            return render_template('register.html', role="Faculty", msg="Email already exists")
        else:
            with connect('labsatyale.sqlite', isolation_level=None, uri=True) as conn:
                with closing(conn.cursor()) as cursor:
                    cursor.execute('''
                        INSERT INTO users (net_id, first_name, last_name, email, password_hash, role)
                        VALUES (?, ?, ?, ?, ?, ?)
                    ''',(net_id, first_name, last_name, email, generate_password_hash(password), role.lower()))
                    cursor.execute('''
                        INSERT INTO faculty (net_id, department)
                        VALUES (?, ?)
                    ''',(net_id, discipline))
                    cursor.execute('''
                        INSERT INTO labs (lab_name, description, website, location, faculty_net_id)
                        VALUES (?, ?, ?, ?, ?)
                    ''', (lab_name, lab_description, lab_website, lab_location, net_id))
                    conn.commit()
            background_jobs.enqueue(f'signup_email:{net_id}', 'signup_email',
                                    {'email': email, 'first_name': first_name})
            return redirect(url_for('profile'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        net_id = request.form['net_id']
        password = request.form['password']
        user = get_user_by_netid_password([net_id, password])
        if user:
            remember = 'remember' in request.form
            login_user(user, remember=remember)
            return redirect(url_for('profile'))
        else:
            return render_template('login.html', msg="Invalid Net ID or Password")
    if not current_user.is_authenticated:
        return render_template('login.html', msg="")
    else:
        return redirect(url_for('profile'))

@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for('index'))

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form['email']
        user = get_user_by_email([email])

        if user:
            background_jobs.enqueue(f'password_reset_email:{uuid.uuid4().hex}',
                                    'password_reset_email', {'email': email})

        # Always show success (prevents user enumeration)
        return render_template(
            'message.html',
            msg="If an account exists, a reset link has been sent."
        )

    return render_template('forgot_password.html')

@app.route('/reset/<token>', methods=['GET', 'POST'])
def reset_password(token):
    email = verify_reset_token(token)

    if not email:
        return render_template(
            'message.html',
            msg="Reset link is invalid or expired."
        )

    if request.method == 'POST':
        new_password = request.form['password']
        user = get_user_by_email([email])
        net_id = user.net_id
        with connect('labsatyale.sqlite') as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''UPDATE users
                   SET password_hash = ?
                   WHERE net_id = ?''',
                (generate_password_hash(new_password), net_id)
            )
            conn.commit()

        return render_template(
            'message.html',
            msg="Your password has been reset. You may now log in."
        )

    return render_template('reset_password.html')

@app.route('/profile')
@login_required
def profile():
    resume_info = get_student_resume(current_user.net_id)
    student_info = None
    faculty_info = None
    email_subscribed = False

    if current_user.role == 'student':
        with closing(connect('labsatyale.sqlite')) as conn:
            cur = conn.cursor()
            cur.execute('''
                SELECT class_year, major, academic_standing
                FROM students WHERE net_id = ?
            ''', (current_user.net_id,))
            result = cur.fetchone()
            if result:
                student_info = {
                    'class_year': result[2] if result[2] == 'Masters' else result[0],
                    'major': result[1],
                    'academic_standing': result[2],
                }
        email_subscribed = is_subscribed(current_user.net_id)
    elif current_user.role == 'faculty':
        with closing(connect('labsatyale.sqlite')) as conn:
            cur = conn.cursor()
            cur.execute('SELECT department FROM faculty WHERE net_id = ?', (current_user.net_id,))
            result = cur.fetchone()
            if result:
                faculty_info = {'department': result[0]}

            cur.execute('SELECT lab_num, lab_name, description, website, location FROM labs WHERE faculty_net_id = ?', (current_user.net_id,))
            lab_result = cur.fetchall()
            if lab_result:
                faculty_info['labs'] = [{'lab_num': lab[0], 'lab_name': lab[1], 'description': lab[2], 'website': lab[3], 'location': lab[4]} for lab in lab_result]

    fellowship_id = _get_faculty_fellowship_id() if current_user.role == 'faculty' else None
    return render_template('profile.html', user=current_user, resume_info=resume_info, student_info=student_info, faculty_info=faculty_info, fellowship_id=fellowship_id, email_subscribed=email_subscribed)

@app.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    if request.method == 'POST':
        old_password = request.form['old_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_new_password']

        user = get_user_by_netid_password([current_user.get_net_id(), old_password])

        if not user:
            return render_template(
                'change_password.html',
                msg="Your old password is incorrect."
            )

        if new_password != confirm_password:
            return render_template(
                'change_password.html',
                msg="New passwords do not match."
            )

        with connect('labsatyale.sqlite') as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''UPDATE users
                   SET password_hash = ?
                   WHERE net_id = ?''',
                (generate_password_hash(new_password), current_user.net_id)
            )
            conn.commit()

        flash("Password updated successfully.", "success")
        return redirect(url_for('profile'))

    return render_template('change_password.html')

@app.route('/upload-resume-apply/<int:fellowship_id>', methods=['POST'])
@login_required
def upload_resume_application(fellowship_id):

    if 'resume' not in request.files:
        flash("No file selected", "error")
        return redirect(url_for('profile'))

    file = request.files['resume']

    if file.filename == '':
        flash("No file selected", "error")
        return redirect(url_for('apply_fellowship', fellowship_id=fellowship_id))

    if not file.filename.lower().endswith('.pdf'):
        flash("Only PDF files are allowed", "error")
        return redirect(url_for('apply_fellowship', fellowship_id=fellowship_id))

    file.seek(0, 2)
    file_size = file.tell()
    file.seek(0)

    if file_size > 10 * 1024 * 1024:
        flash("File size must be less than 10 MB", "error")
        return redirect(url_for('apply_fellowship', fellowship_id=fellowship_id))

    resume_data = file.read()
    filename = secure_filename(file.filename)

    if update_student_resume(current_user.net_id, resume_data, filename):
        flash("Resume uploaded successfully", "success")
    else:
        flash("Failed to upload resume", "error")

    return redirect(url_for('apply_fellowship', fellowship_id=fellowship_id))

@app.route('/upload-resume', methods=['POST'])
@login_required
def upload_resume():
    if 'resume' not in request.files:
        flash("No file selected", "error")
        return redirect(url_for('profile'))

    file = request.files['resume']

    if file.filename == '':
        flash("No file selected", "error")
        return redirect(url_for('profile'))

    if not file.filename.lower().endswith('.pdf'):
        flash("Only PDF files are allowed", "error")
        return redirect(url_for('profile'))

    file.seek(0, 2)  
    file_size = file.tell()
    file.seek(0) 

    if file_size > 10 * 1024 * 1024:
        flash("File size must be less than 10 MB", "error")
        return redirect(url_for('profile'))

    resume_data = file.read()
    filename = secure_filename(file.filename)

    if update_student_resume(current_user.net_id, resume_data, filename):
        flash("Resume uploaded successfully", "success")
    else:
        flash("Failed to upload resume", "error")

    return redirect(url_for('profile'))

@app.route('/view-resume')
@login_required
def view_resume():
    resume_info = get_student_resume(current_user.net_id)

    if not resume_info:
        return "No resume uploaded", 404

    resume_data = resume_info['data']
    filename = resume_info['filename']

    return Response(
        resume_data,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"inline; filename={filename}"}
    )

@app.route('/download-resume')
@login_required
def download_resume():
    resume_info = get_student_resume(current_user.net_id)
    if not resume_info:
        flash("No resume found", "error")
        return redirect(url_for('profile'))

    return send_file(
        io.BytesIO(resume_info['data']),
        mimetype='application/pdf',
        as_attachment=True,
        download_name=resume_info['filename']
    )

@app.route('/update-profile', methods=['POST'])
@login_required
def update_profile():
    first_name = request.form.get('first_name', '').strip()
    last_name = request.form.get('last_name', '').strip()

    if not first_name or not last_name:
        flash("First name and last name are required", "error")
        return redirect(url_for('profile'))

    try:
        with closing(connect('labsatyale.sqlite', timeout=10.0)) as conn:
            cur = conn.cursor()
            cur.execute('''
                UPDATE users
                SET first_name = ?, last_name = ?
                WHERE net_id = ?
            ''', (first_name, last_name, current_user.net_id))

            if current_user.role == 'student':
                major = request.form.get('major', '').strip()
                class_year = request.form.get('class_year', '')
                standing_by_year = {
                    '2029': 'Freshman',
                    '2028': 'Sophomore',
                    '2027': 'Junior',
                    '2026': 'Senior',
                    'Masters': 'Masters',
                }
                academic_standing = standing_by_year.get(class_year)
                stored_class_year = class_year if class_year.isdigit() else None

                if major:
                    cur.execute('''
                        UPDATE students
                        SET major = ?, class_year = ?, academic_standing = ?
                        WHERE net_id = ?
                    ''', (
                        major, stored_class_year, academic_standing,
                        current_user.net_id
                    ))

            conn.commit()

        current_user.first_name = first_name
        current_user.last_name = last_name

        # Handle email notification subscription after main transaction
        email_notifications = request.form.get("email_notifications")
        if email_notifications == "on":
            subscribe_to_notifications(current_user.get_net_id())
        elif email_notifications == "off":
            unsubscribe_from_notifications(current_user.get_net_id())

        flash("Profile updated successfully!", "success")
    except Exception as e:
        flash("Failed to update profile", "error")
        print(f"Error updating profile: {e}")

    return redirect(url_for('profile'))

def notify_users(fellow_name, class_years):
    try:
        subscribers = get_notification_subscribers()
        if not subscribers:
            return True

        emails = [s[1] for s in subscribers if s[1]]
        if not emails:
            return True

        smtp_email = os.environ.get("SMTP_EMAIL")
        smtp_password = os.environ.get("SMTP_PASSWORD")

        if not smtp_email or not smtp_password:
            return False

        smtp = smtplib.SMTP('smtp.gmail.com', 587, timeout=10)
        smtp.ehlo()
        smtp.starttls()
        smtp.login(smtp_email, smtp_password)
        subject = f"New Fellowship Posted: {fellow_name} for Class Years {', '.join(class_years)}"
        msg = MIMEMultipart()
        msg['Subject'] = subject
        text = f"A new fellowship '{fellow_name}' has been posted for class years {', '.join(class_years)}. Check it out at LabsAtYale. To unsubscribe from these notifications, update your profile settings."
        msg.attach(MIMEText(text))
        smtp.sendmail(from_addr=smtp_email, to_addrs=emails, msg=msg.as_string())
        smtp.quit()
        return True
    except Exception as e:
        app.logger.warning('Fellowship notification delivery failed: %s', type(e).__name__)
        return False


def send_acceptance_email(application):
    """Notify a student that a faculty member accepted their application."""
    smtp_email = os.environ.get("SMTP_EMAIL")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    if not smtp_email or not smtp_password:
        return False

    student_name = application['student_first_name']
    fellowship_name = application['fellowship_name']
    lab_name = application['lab_name']
    recipient = application['student_email']
    subject = f"Fellowship application accepted: {fellowship_name}"
    body = f"""Hi {student_name},

Congratulations! Your application for {fellowship_name} with {lab_name} has been accepted.

Please log in to LabsAtYale to view your updated application status. The faculty member or lab may contact you with next steps.

– LabsAtYale Team
"""

    message = MIMEMultipart()
    message['From'] = smtp_email
    message['To'] = recipient
    message['Subject'] = subject
    message.attach(MIMEText(body))

    try:
        smtp = smtplib.SMTP('smtp.gmail.com', 587, timeout=10)
        smtp.starttls()
        smtp.login(smtp_email, smtp_password)
        smtp.sendmail(smtp_email, recipient, message.as_string())
        smtp.quit()
        return True
    except Exception as e:
        print(f"Error sending acceptance email: {e}")
        return False

def send_signup_email(email, first_name):
    try:
        smtp_email = os.environ.get("SMTP_EMAIL")
        smtp_password = os.environ.get("SMTP_PASSWORD")
        if not smtp_email or not smtp_password:
            return False

        subject = "Welcome to LabsAtYale 🎉"
        body = f"""
Hi {first_name},

You’ve successfully signed up for LabsAtYale!

You can now log in, explore labs, and stay updated on new opportunities.

If you did not create this account, please contact us immediately.

– LabsAtYale Team
"""

        msg = MIMEMultipart()
        msg["From"] = smtp_email
        msg["To"] = email
        msg["Subject"] = subject
        msg.attach(MIMEText(body))

        smtp = smtplib.SMTP("smtp.gmail.com", 587, timeout=10)
        smtp.starttls()
        smtp.login(smtp_email, smtp_password)
        smtp.sendmail(smtp_email, email, msg.as_string())
        smtp.quit()
        return True

    except Exception as e:
        app.logger.warning('Signup email delivery failed: %s', type(e).__name__)
        return False

def generate_reset_token(email):
    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    return s.dumps(email, salt='password-reset')

def verify_reset_token(token, expiration=3600):
    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        email = s.loads(token, salt='password-reset', max_age=expiration)
    except Exception:
        return None
    return email

def send_password_reset_email(email):
    token = generate_reset_token(email)
    base_url = os.environ.get('APP_BASE_URL')
    if not base_url:
        return False
    reset_url = base_url.rstrip('/') + '/reset/' + quote(token, safe='')

    smtp_email = os.environ.get("SMTP_EMAIL")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    if not smtp_email or not smtp_password:
        return False

    subject = "Reset your LabsAtYale password"
    body = f"""
We received a request to reset your password.

Click the link below to choose a new password:
{reset_url}

This link expires in 1 hour.

If you did not request this, you can safely ignore this email.
"""

    msg = MIMEMultipart()
    msg['From'] = smtp_email
    msg['To'] = email
    msg['Subject'] = subject
    msg.attach(MIMEText(body))

    try:
        smtp = smtplib.SMTP('smtp.gmail.com', 587, timeout=10)
        smtp.starttls()
        smtp.login(smtp_email, smtp_password)
        smtp.sendmail(smtp_email, email, msg.as_string())
        smtp.quit()
        return True
    except Exception as error:
        app.logger.warning('Password reset delivery failed: %s', type(error).__name__)
        return False


def _extract_website_content(website):
    response = requests.get(website, timeout=10)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    content = {}

    # 1. Extract page title
    content["title"] = (
        soup.title.get_text(strip=True) if soup.title else ""
    )

    # 2. Extract metadata
    metadata = {}

    for name in ["description", "keywords"]:
        tag = soup.find("meta", attrs={"name": name})

        if tag:
            metadata[name] = tag.get("content", "")

    content["metadata"] = metadata

    # 3. Extract structured data
    structured_data = []

    for script in soup.find_all(
        "script", type="application/ld+json"
    ):
        try:
            structured_data.append(
                json.loads(script.get_text())
            )
        except json.JSONDecodeError:
            continue

    content["structured_data"] = structured_data

    # 4. Remove unnecessary elements
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    # 5. Extract regular text
    content["body"] = soup.get_text(
        separator="\n",
        strip=True
    )[:12000]

    return content

class _DescriptionRateLimitError(Exception):
    def __init__(self, retry_after):
        super().__init__("Fellowship description generation limit reached")
        self.retry_after = retry_after


def generate_job_description(
    website_content, approach_id="structured", fellowship_name=""
):
    """Backward-compatible wrapper around the versioned LangChain pipelines."""
    return generate_fellowship_description(
        website_content, approach_id, fellowship_name
    )


def _generate_description_with_cache(
    website_content, approach_id, fellowship_name, faculty_net_id
):
    source = json.dumps(website_content, sort_keys=True, ensure_ascii=False).encode()
    cache_key = _ai_cache_key('fellowship_description', source, {
        "approach": approach_id,
        "prompt_version": DESCRIPTION_PROMPT_VERSION,
        "fellowship_name": fellowship_name,
    })
    cached = get_cached_ai_result(cache_key)
    if cached is not None:
        return cached["description"], True

    limit, window = AI_RATE_LIMITS['fellowship_description']
    allowed, retry_after = consume_ai_rate_limit(
        faculty_net_id, 'fellowship_description', limit, window
    )
    if not allowed:
        raise _DescriptionRateLimitError(retry_after)

    description = generate_job_description(
        website_content, approach_id, fellowship_name
    )
    cache_ai_result(
        cache_key,
        'fellowship_description',
        faculty_net_id,
        {"description": description},
    )
    return description, False

@app.route('/fellowships/generate_description', methods=['POST'])
@role_required('faculty')
def generate_description():
    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "generate")

    if mode == "preference":
        comparison_id = str(data.get("comparison_id") or "").strip()
        preferred_slot = str(data.get("preferred") or "").strip().upper()
        if not comparison_id or preferred_slot not in {"A", "B", "TIE"}:
            return jsonify({"error": "comparison_id and preferred A, B, or tie are required"}), 400
        comparison = get_description_comparison(
            comparison_id, current_user.net_id
        )
        if not comparison:
            return jsonify({"error": "Comparison not found"}), 404
        if comparison["preferred"] is not None:
            return jsonify({"error": "A preference was already recorded"}), 409
        preferred_approach = {
            "A": comparison["approach_a"],
            "B": comparison["approach_b"],
            "TIE": "tie",
        }[preferred_slot]
        analytics_client.register_genai_approaches(description_approach_metadata())
        recorded = analytics_client.record_genai_preference(
            comparison_id,
            comparison["approach_a"],
            comparison["approach_b"],
            preferred_approach,
        )
        if not recorded:
            return jsonify({
                "error": "Analytics is temporarily unavailable; your preference was not recorded."
            }), 503
        if not mark_description_preference(
            comparison_id, current_user.net_id, preferred_approach
        ):
            return jsonify({"error": "A preference was already recorded"}), 409
        return jsonify({"recorded": True, "preferred": preferred_slot})

    if mode not in {"generate", "compare"}:
        return jsonify({"error": "Unsupported generation mode"}), 400

    if request.method == 'POST':
        with closing(connect('labsatyale.sqlite')) as conn:
            cur = conn.cursor()
            cur.execute('SELECT website FROM labs WHERE faculty_net_id = ?', (current_user.net_id,))
            result = cur.fetchone()


    if result is None:
        return jsonify({'error': 'Lab not found'}), 404

    website = result[0]
    if not website:
        return jsonify({'error': 'Add a lab website before generating a description'}), 400

    fellowship_name = str(data.get("fellowship_name") or "").strip()[:200]
    compare = mode == "compare" or data.get("compare") is True
    analytics_client.register_genai_approaches(description_approach_metadata())

    try:
        website_content = _extract_website_content(website)
        if compare:
            approach_a, approach_b = random.SystemRandom().sample(
                list(DESCRIPTION_APPROACHES), 2
            )
            description_a, cached_a = _generate_description_with_cache(
                website_content, approach_a, fellowship_name, current_user.net_id
            )
            description_b, cached_b = _generate_description_with_cache(
                website_content, approach_b, fellowship_name, current_user.net_id
            )
            comparison_id = uuid.uuid4().hex
            create_description_comparison(
                comparison_id,
                current_user.net_id,
                approach_a,
                approach_b,
                description_a,
                description_b,
            )
            return jsonify({
                "comparison_id": comparison_id,
                "candidates": [
                    {"slot": "A", "description": description_a, "cached": cached_a},
                    {"slot": "B", "description": description_b, "cached": cached_b},
                ],
            })

        approach_id = str(data.get("approach") or "").strip()
        if not approach_id:
            approach_id = random.SystemRandom().choice(list(DESCRIPTION_APPROACHES))
        if approach_id not in DESCRIPTION_APPROACHES:
            return jsonify({"error": "Unknown generation approach"}), 400
        description, cached = _generate_description_with_cache(
            website_content, approach_id, fellowship_name, current_user.net_id
        )
        return jsonify({
            "description": description,
            "approach": approach_id,
            "cached": cached,
        })
    except _DescriptionRateLimitError as exc:
        response = jsonify({
            "error": "AI generation limit reached. Please try again later.",
            "retry_after": exc.retry_after,
        })
        response.headers["Retry-After"] = str(exc.retry_after)
        return response, 429
    except requests.RequestException:
        app.logger.exception("Unable to read the faculty lab website")
        return jsonify({"error": "The lab website could not be read."}), 502
    except Exception:
        app.logger.exception("Unable to generate fellowship description")
        return jsonify({"error": "The AI description service is unavailable."}), 502
