"""Small, bounded scheduling workflow; Google checks are never delegated to an LLM."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import calendar_agent
import calendar_store
import database


def validate_plan(plan):
    try:
        duration = int(plan.get('duration', 30))
        slot_count = calendar_agent.validate_slot_count(plan.get('slot_count', 3))
        days_ahead = int(plan.get('days_ahead', 7))
        zone_name = plan.get('zone_name', 'America/New_York')
    except (TypeError, ValueError, AttributeError) as exc:
        raise calendar_agent.CalendarError('Choose valid interview preferences.') from exc
    if duration not in (15, 30, 45, 60) or days_ahead not in (7, 14):
        raise calendar_agent.CalendarError('Choose a valid interview length and search window.')
    if zone_name not in calendar_agent.SCHEDULING_ZONES:
        raise calendar_agent.CalendarError('Choose a supported US time zone.')
    return {'duration': duration, 'slot_count': slot_count,
            'days_ahead': days_ahead, 'zone_name': zone_name}


def shared_busy(faculty_net_id, student_net_id, begin, end, timeout=5,
                require_student=False):
    """Return Busy intervals only; never copy calendar event details to the other user."""
    participants = []
    for index, net_id in enumerate((faculty_net_id, student_net_id)):
        encrypted = calendar_store.get_connection(net_id)
        if not encrypted:
            if index == 1 and not require_student:
                continue
            who = 'Student' if index else 'Faculty'
            raise calendar_agent.CalendarError(f'{who} must connect Google Calendar first.')
        participants.append(encrypted)

    def intervals(encrypted):
        token = calendar_agent.access_token(encrypted, timeout)
        return calendar_agent.busy_periods(token, begin, end, timeout)

    with ThreadPoolExecutor(max_workers=len(participants)) as executor:
        return [period for calendar_busy in executor.map(intervals, participants)
                for period in calendar_busy]


def propose_for_participant(application_id, user_net_id):
    request = calendar_store.assistant_request(application_id, user_net_id)
    if not request:
        return 'No scheduling request is ready.'
    if request['status'] not in ('waiting_student', 'needs_attention', 'processing'):
        return None
    # Do not claim a request while either calendar is disconnected.
    conversation = database.get_application_conversation(application_id, user_net_id)
    if not conversation or conversation['status'] in ('accepted', 'rejected'):
        return 'This application cannot schedule an interview.'
    if not calendar_store.get_connection(conversation['faculty_net_id']):
        return 'Faculty must connect Google Calendar first.'
    if not calendar_store.get_connection(conversation['student_net_id']):
        return 'Waiting for the student to connect Google Calendar.'
    claim = calendar_store.claim_assistant_request(application_id)
    if not claim:
        return 'A scheduling attempt is already running or an interview offer is open.'
    conversation = claim['conversation']
    try:
        plan = validate_plan(claim['plan'])
        context_message_id = claim['plan'].get('duration_context_message_id')
        if context_message_id is not None:
            newer_duration = calendar_agent.faculty_interview_minutes(
                database.get_application_conversation(application_id, user_net_id),
                after_message_id=int(context_message_id))
            if newer_duration:
                plan['duration'] = newer_duration
        zone = ZoneInfo(plan['zone_name'])
        first = datetime.now(zone).date() + timedelta(days=1)
        last = first + timedelta(days=plan['days_ahead'] - 1)
        begin = datetime.combine(first, time.min, zone).astimezone(timezone.utc)
        end = datetime.combine(last + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
        busy = shared_busy(conversation['faculty_net_id'],
                           conversation['student_net_id'], begin, end,
                           require_student=True)
        slots = calendar_agent.slots_for_window(
            first.isoformat(), last.isoformat(), plan['duration'], plan['zone_name'],
            busy, slot_count=plan['slot_count'])
        if not slots:
            raise calendar_agent.CalendarError(
                'No shared free times were found. Change the window or ask for availability.')
        labels = '\n'.join(f'• {calendar_agent.format_slot(slot, plan["zone_name"])}'
                           for slot in slots)
        body = (f'Scheduling assistant for {conversation["faculty_name"]}: '
                f'Here are {len(slots)} shared interview options for '
                f'{conversation["fellowship_name"]}.\n\n'
                f'Interview length: {plan["duration"]} minutes.\n\n'
                f'Available times:\n{labels}\n\n'
                'Please choose a time here, or decline and suggest alternatives. '
                'This offer expires within 48 hours or shortly before the last option.')
        offer_id = calendar_store.create_offer(
            application_id, conversation['faculty_net_id'], slots, plan['zone_name'], body)
        if not offer_id:
            raise calendar_agent.CalendarError('Interview status changed. Refresh the conversation.')
        calendar_store.finish_assistant_request(application_id, offer_id=offer_id)
        return None
    except calendar_agent.CalendarError as error:
        calendar_store.finish_assistant_request(application_id, error=str(error))
        return str(error)
