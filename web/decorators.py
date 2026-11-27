from functools import wraps

from flask import flash, redirect, url_for
from flask_login import current_user, login_required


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
                return redirect(url_for('fellowship.index'))
            return view(*args, **kwargs)
        return wrapped
    return decorator
