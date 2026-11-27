import os
from flask import Flask
from flask_login import LoginManager
from dotenv import load_dotenv

# Initialize the extension independently of the application.
login_manager = LoginManager()


def create_app(test_config=None):
    load_dotenv()

    app = Flask(__name__)

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("APP_SECRET_KEY")
    )

    if test_config:
        app.config.update(test_config)

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("APP_SECRET_KEY is not set.")

    login_manager.init_app(app)
    login_manager.login_view = "login"

    return app
