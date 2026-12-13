"""Deliver queued application-message emails outside the web request process."""

import logging
import time

from database import claim_next_message_email, finish_message_email, message_exists
from fellowship import send_message_email


logger = logging.getLogger(__name__)


def deliver_next_email():
    message = claim_next_message_email()
    if message is None:
        return False
    message_id = message['message_id']
    if not message_exists(message_id):
        return True
    sent = send_message_email(message)
    finish_message_email(message_id, sent)
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            if not deliver_next_email():
                time.sleep(1)
        except Exception:
            logger.exception('Application email worker failed; retrying')
            time.sleep(2)


if __name__ == '__main__':
    main()
