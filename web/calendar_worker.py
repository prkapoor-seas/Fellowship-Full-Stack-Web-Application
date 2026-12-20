"""Process durable Google Calendar and acceptance-email jobs outside Flask requests."""

import logging
import time
from contextlib import closing
from datetime import datetime, timezone

import background_jobs
import calendar_agent
import calendar_assistant
import calendar_store
import database
import fellowship


logger = logging.getLogger(__name__)


class PermanentJobError(Exception):
    """The current booking cannot succeed without a new choice or review."""


def _book(application_id, offer_id):
    faculty_net_id = _faculty_for_offer(application_id, offer_id)
    if not faculty_net_id:
        return
    offers = calendar_store.offers_for_application(application_id, faculty_net_id)
    offer = next((item for item in offers or [] if item['offer_id'] == offer_id), None)
    if not offer:
        return
    conversation = database.get_application_conversation(application_id, faculty_net_id)
    if not conversation:
        return
    if offer['status'] == 'booked' and conversation['status'] == 'rejected':
        calendar_store.begin_cancellation(application_id, offer_id, faculty_net_id)
        background_jobs.enqueue(f'calendar_cancel:{offer_id}', 'calendar_cancel',
                                {'application_id': application_id, 'offer_id': offer_id,
                                 'faculty_net_id': faculty_net_id})
        return
    if offer['status'] != 'booking':
        return
    slot = offer['slots'][offer['selected_index']]
    encrypted = calendar_store.get_connection(conversation['faculty_net_id'])
    if not encrypted:
        raise calendar_agent.CalendarError('Faculty must reconnect Google Calendar to book this interview.')
    token = calendar_agent.access_token(encrypted, timeout=6)
    event = calendar_agent.get_event(token, offer_id)
    if conversation['status'] == 'rejected':
        if event and event.get('status') != 'cancelled':
            if not calendar_agent.event_matches(event, conversation['student_email'], slot):
                raise PermanentJobError('Existing Google event needs faculty review before cancellation.')
            calendar_agent.delete_event(token, offer_id)
        calendar_store.cancel_unconfirmed_booking(offer_id)
        return
    if event and event.get('status') == 'cancelled':
        calendar_store.release_slot(offer_id)
        raise PermanentJobError('The Google Calendar event was cancelled. Choose another time.')
    if event:
        if not calendar_agent.event_matches(event, conversation['student_email'], slot):
            raise PermanentJobError('Existing Google event needs faculty review before booking.')
    else:
        if datetime.fromisoformat(slot['start']) <= datetime.now(timezone.utc):
            calendar_store.release_slot(offer_id)
            raise PermanentJobError('The selected interview time has passed.')
        busy = calendar_assistant.shared_busy(
            conversation['faculty_net_id'], conversation['student_net_id'],
            datetime.fromisoformat(slot['start']), datetime.fromisoformat(slot['end']))
        if busy:
            calendar_store.release_slot(offer_id)
            raise PermanentJobError('The selected interview time is no longer free.')
        calendar_agent.create_event(token, offer_id, conversation['student_email'],
                                    conversation['fellowship_name'], slot)
    calendar_store.finish_booking(offer_id, offer_id)
    latest = database.get_application_conversation(application_id,
                                                    conversation['faculty_net_id'])
    if latest and latest['status'] == 'rejected':
        calendar_store.begin_cancellation(application_id, offer_id,
                                          conversation['faculty_net_id'])
        background_jobs.enqueue(f'calendar_cancel:{offer_id}', 'calendar_cancel',
                                {'application_id': application_id, 'offer_id': offer_id,
                                 'faculty_net_id': conversation['faculty_net_id']})


def _faculty_for_offer(application_id, offer_id):
    # The queued identity was authorized when the student claimed the slot.
    with closing(calendar_store._connection()) as conn:
        row = conn.execute('''SELECT faculty_net_id FROM interview_offers
                              WHERE application_id = ? AND offer_id = ?''',
                           (application_id, offer_id)).fetchone()
        return row['faculty_net_id'] if row else None


def _send_offer(application_id, faculty_net_id, generation, body):
    preview = calendar_store.get_preview(application_id, faculty_net_id)
    if not preview or preview['generation'] != generation or preview['status'] != 'ready':
        return
    if time.time() - preview['created_at_epoch'] > 900:
        raise PermanentJobError('Interview preview expired. Find available times again.')
    conversation = database.get_application_conversation(application_id, faculty_net_id)
    if not conversation or conversation['status'] in ('accepted', 'rejected'):
        return
    if not calendar_store.get_connection(faculty_net_id):
        raise calendar_agent.CalendarError('Connect Google Calendar first.')
    result = preview['result']
    slots = result['slots']
    if any(datetime.fromisoformat(slot['start']) <= datetime.now(timezone.utc)
           for slot in slots):
        raise PermanentJobError('Interview times have passed. Find available times again.')
    busy = calendar_assistant.shared_busy(
        faculty_net_id, conversation['student_net_id'],
        min(datetime.fromisoformat(slot['start']) for slot in slots),
        max(datetime.fromisoformat(slot['end']) for slot in slots))
    if any(datetime.fromisoformat(slot['start']) < busy_end
           and datetime.fromisoformat(slot['end']) > busy_start
           for slot in slots for busy_start, busy_end in busy):
        raise PermanentJobError('Availability changed. Find available times again.')
    offer_id = calendar_store.create_offer(application_id, faculty_net_id,
                                           slots, result['zone_name'], body,
                                           preview_generation=generation)
    if offer_id:
        calendar_store.clear_preview(application_id, faculty_net_id, generation)
    elif offer_id is False:
        # An already open offer makes a duplicate send unnecessary.
        if calendar_store.scheduling_state(
                calendar_store.offers_for_application(application_id,
                                                       faculty_net_id)) != 'ready':
            calendar_store.clear_preview(application_id, faculty_net_id, generation)


def run_next_job():
    job = background_jobs.claim_next()
    if not job:
        return False
    key, kind, payload = job['job_key'], job['kind'], job['payload']
    try:
        if kind in ('calendar_cancel', 'calendar_reconcile', 'calendar_reschedule'):
            conversation = database.get_application_conversation(
                payload['application_id'], payload['faculty_net_id'])
            if conversation:
                offers = calendar_store.offers_for_application(
                    payload['application_id'], payload['faculty_net_id'])
                error = fellowship._sync_calendar_meeting(conversation, offers)
                if error:
                    raise calendar_agent.CalendarError(error)
            if kind == 'calendar_reschedule' and conversation:
                result = calendar_store.save_assistant_request(
                    payload['application_id'], payload['faculty_net_id'], payload['plan'])
                if result:
                    error = calendar_assistant.propose_for_participant(
                        payload['application_id'], payload['faculty_net_id'])
                    if error and not error.startswith('Waiting for the student'):
                        raise calendar_agent.CalendarError(error)
        elif kind == 'calendar_book':
            _book(payload['application_id'], payload['offer_id'])
        elif kind == 'calendar_propose':
            error = calendar_assistant.propose_for_participant(
                payload['application_id'], payload['user_net_id'])
            if error and not error.startswith('Waiting for the student'):
                raise calendar_agent.CalendarError(error)
        elif kind == 'calendar_preview':
            form = calendar_store.claim_preview(
                payload['application_id'], payload['faculty_net_id'],
                payload['generation'])
            if form is not None:
                try:
                    result = fellowship.build_interview_preview(
                        payload['application_id'], payload['faculty_net_id'], form)
                except calendar_agent.CalendarError as error:
                    calendar_store.finish_preview(payload['application_id'],
                                                  payload['generation'], error=str(error))
                except Exception:
                    calendar_store.finish_preview(
                        payload['application_id'], payload['generation'],
                        error='Could not find interview times. Please try again.')
                    logger.exception('Interview preview failed')
                else:
                    calendar_store.finish_preview(payload['application_id'],
                                                  payload['generation'], result=result)
        elif kind == 'calendar_send_offer':
            _send_offer(payload['application_id'], payload['faculty_net_id'],
                        payload['generation'], payload['body'])
        elif kind == 'acceptance_email':
            details = database.get_application_decision_details(
                payload['application_id'], payload['faculty_net_id'])
            if details and details['status'] == 'accepted' and not fellowship.send_acceptance_email(details):
                raise RuntimeError('Acceptance email delivery failed; check SMTP settings.')
        elif kind == 'signup_email':
            if not fellowship.send_signup_email(payload['email'], payload['first_name']):
                raise RuntimeError('Signup email delivery failed; check SMTP settings.')
        elif kind == 'password_reset_email':
            with fellowship.app.app_context():
                if not fellowship.send_password_reset_email(payload['email']):
                    raise RuntimeError('Password reset email delivery failed; check SMTP settings.')
        elif kind == 'fellowship_email':
            if not fellowship.notify_users(payload['fellowship_name'],
                                           payload['class_years']):
                raise RuntimeError('Fellowship email delivery failed; check SMTP settings.')
        else:
            raise ValueError('Unknown background job')
    except Exception as exc:
        logger.warning('Background job %s failed: %s', key, type(exc).__name__)
        safe_error = (str(exc) if isinstance(exc, (calendar_agent.CalendarError,
                                                   PermanentJobError))
                      else 'The background operation failed. Please retry.')
        background_jobs.finish(key, safe_error,
                               permanent=isinstance(exc, PermanentJobError))
    else:
        background_jobs.finish(key)
    return True


def check_next_calendar_connection():
    connection = calendar_store.claim_connection_check()
    if not connection:
        return False
    user_net_id = connection['user_net_id']
    try:
        token = calendar_agent.access_token(connection['refresh_token_ciphertext'], timeout=6)
        calendar_agent.calendar_ids(token, timeout=6)
    except calendar_agent.CalendarReconnectRequired as error:
        calendar_store.finish_connection_check(user_net_id, 'reconnect_required', error)
    except calendar_agent.CalendarError as error:
        calendar_store.finish_connection_check(user_net_id, 'temporary_error', error)
    else:
        calendar_store.finish_connection_check(user_net_id, 'ok')
    return True


def recover_missing_cancellations():
    for offer in calendar_store.rejected_booked_offers():
        if calendar_store.begin_cancellation(offer['application_id'],
                                             offer['offer_id'],
                                             offer['faculty_net_id']):
            background_jobs.enqueue(f'calendar_cancel:{offer["offer_id"]}',
                                    'calendar_cancel', offer)
    for offer in calendar_store.pending_cancellations():
        offer_id = offer['offer_id']
        if (background_jobs.status(f'calendar_cancel:{offer_id}')
                or background_jobs.status(f'calendar_reschedule:{offer_id}')):
            continue
        background_jobs.enqueue(f'calendar_cancel:{offer_id}', 'calendar_cancel',
                                {'application_id': offer['application_id'],
                                 'offer_id': offer_id,
                                 'faculty_net_id': offer['faculty_net_id']})


def main():
    logging.basicConfig(level=logging.INFO)
    last_recovery = 0
    while True:
        try:
            if time.monotonic() - last_recovery >= 60:
                recover_missing_cancellations()
                last_recovery = time.monotonic()
            worked = run_next_job()
            checked = check_next_calendar_connection()
            if not worked and not checked:
                time.sleep(2)
        except Exception:
            logger.exception('Calendar worker failed; retrying')
            time.sleep(2)


if __name__ == '__main__':
    main()
