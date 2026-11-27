import os
from .hooks import (
    _ensure_visitor_id,
    _persist_visitor_id,
    _tag_app_version
)
from .extensions import login_manager
from flask import Flask
from dotenv import load_dotenv

# Importing auth registers the Flask-Login user loader.
from . import auth  # noqa: F401

def create_app(test_config=None):
    load_dotenv()

    app = Flask(__name__)

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("APP_SECRET_KEY")
    )

    if test_config is not None:
        app.config.update(test_config)

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("APP_SECRET_KEY is not set.")

    app.before_request(_ensure_visitor_id)
    app.after_request(_persist_visitor_id)
    app.after_request(_tag_app_version)

    login_manager.init_app(app)
    login_manager.login_view = "fellowship.login"

    from .fellowship import fellowship_bp
    app.register_blueprint(fellowship_bp)

    return app
