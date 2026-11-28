from web.database import get_fellowship_by_id
from web.exceptions import FellowshipNotFoundError
from web.repositories.application_repository import create_application

def apply_for_fellowship(fellowship_id, student_net_id, questions):
    """
    Handle the business logic for submitting
    a fellowship application.
    """
    # Your implementation
    fellowship = get_fellowship_by_id(fellowship_id)

    if not fellowship:
        raise FellowshipNotFoundError("Invalid fellowship id")

    create_application(fellowship_id, student_net_id, questions)

    return fellowship